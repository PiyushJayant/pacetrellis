"""Exercise ADK's event and session behavior at the private runtime boundary."""

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from google.adk.errors.already_exists_error import AlreadyExistsError
from google.adk.events.event import Event
from google.adk.events.event_actions import EventActions
from google.adk.sessions.base_session_service import GetSessionConfig
from google.adk.sessions.session import Session
from google.genai import types

from productivity_intelligence import chat_session_store
from productivity_intelligence.chat_session_store import TenantSessionService
from productivity_intelligence.identity import RequestIdentity, identity_scope

ACTOR = RequestIdentity(uuid4(), uuid4(), "user", "test", "member")
SCOPE = {"app_name": "productivity_intelligence", "user_id": str(ACTOR.subject_id)}
ARGS = {**SCOPE, "session_id": "lesson-2"}
ROW = dict(session_id="lesson-2", version=4, updated_at=2.5, state={}, events=[])


@pytest.fixture
def store(monkeypatch):
    execute = AsyncMock(return_value=ROW)
    monkeypatch.setattr(chat_session_store, "execute", execute)
    with identity_scope(ACTOR):
        yield TenantSessionService(), execute


def test_append_round_trips_adk_events_and_temp_keys_remain_invocation_local(store):
    service, execute = store
    initial = {"user:tz": "UTC", "temp:scratch": 0}
    execute.return_value = dict(ROW, state={"user:tz": "UTC"})
    session = asyncio.run(service.create_session(**ARGS, state=initial))
    execute.assert_awaited_once_with(
        "session_create", {"session_id": session.id, "state": {"user:tz": "UTC"}}
    )
    event = Event(
        author="task_agent",
        invocation_id="a1",
        content=types.Content(role="model", parts=[types.Part.from_text(text="Lesson 1")]),
        actions=EventActions(state_delta={"progress": 1, "temp:status": "local"}),
    )
    execute.return_value = dict(ROW, version=8, updated_at=3.0)
    assert asyncio.run(service.append_event(session, event)) is event
    op, payload = execute.await_args.args
    assert op == "session_append" and payload["version"] == 4
    assert payload["state"] == payload["event"]["actions"]["state_delta"] == {"progress": 1}
    assert session.state == {"user:tz": "UTC", "progress": 1, "temp:status": "local"}
    assert session.last_update_time == 3.0
    assert event.actions.state_delta == {"progress": 1}
    assert Event.model_validate(payload["event"]) == event
    assert str(ACTOR.tenant_id) not in session.model_dump_json()
    assert "_storage_update_marker" not in session.model_dump()
    execute.return_value = dict(ROW, version=9)
    asyncio.run(service.append_event(session, Event(author="user")))
    assert execute.await_args.args[1]["version"] == 8


@pytest.mark.parametrize("event", [
    Event(author="assistant", content=types.Content(
        role="model", parts=[types.Part(text="Authoriz"), types.Part(text="ation: Bearer canary")],
    )),
    Event(author="assistant", error_code="canary"),
    Event(author="assistant", finish_reason=types.FinishReason.MAX_TOKENS, content=types.Content(
        role="model", parts=[types.Part(text="truncated canary")],
    )),
    Event(author="assistant", error_message="provider error canary", content=types.Content(
        role="model", parts=[types.Part(text="success canary")],
    )),
])
def test_unsafe_model_output_cannot_be_replayed_from_session_history(store, event):
    service, execute = store
    execute.return_value = dict(ROW, events=[event.model_dump(mode="json")])
    session = asyncio.run(service.get_session(**ARGS))
    assert "canary" not in session.model_dump_json()
    assert session.events[0].error_code == "REPLY_UNAVAILABLE"
    execute.return_value = dict(ROW, version=5)
    saved = asyncio.run(service.append_event(session, event))
    assert "canary" not in str(execute.await_args.args)
    assert saved.error_code == "REPLY_UNAVAILABLE"
    assert "canary" not in session.model_dump_json()


def test_partial_events_and_failed_appends_do_not_mutate_session(store):
    service, execute = store
    session = asyncio.run(service.get_session(**ARGS))
    execute.reset_mock()
    partial = Event(author="task_agent", partial=True)
    assert asyncio.run(service.append_event(session, partial)) is partial
    execute.assert_not_awaited()
    execute.return_value = {"conflict": True}
    event = Event(author="task_agent", actions=EventActions(state_delta={"temp:new": True}))
    with pytest.raises(ValueError, match="stale"):
        asyncio.run(service.append_event(session, event))
    assert not session.events and not session.state and session.last_update_time == 2.5
    assert event.actions.state_delta == {"temp:new": True}
    execute.side_effect = PermissionError("Access revoked")
    with pytest.raises(PermissionError):
        asyncio.run(service.append_event(session, event))
    assert not session.events and not session.state


def test_get_filters_events_and_list_omits_content(store):
    service, execute = store
    events = [Event(author="user", timestamp=i).model_dump(mode="json") for i in (10, 20, 30)]
    row = dict(ROW, events=events, state={"private": 1})
    for config, timestamps, limit in [
        (None, [10, 20, 30], 16),
        (GetSessionConfig(after_timestamp=20), [20, 30], 16),
        (GetSessionConfig(num_recent_events=1, after_timestamp=10), [30], 1),
        (GetSessionConfig(num_recent_events=0), [], 0),
        (GetSessionConfig(num_recent_events=-1), [], 0),
    ]:
        execute.return_value = dict(row, events=[e for e in events if e["timestamp"] in timestamps])
        session = asyncio.run(service.get_session(**ARGS, config=config))
        payload = {"session_id": ARGS["session_id"], "num_recent_events": limit}
        if config and config.after_timestamp is not None:
            payload["after_timestamp"] = config.after_timestamp
        execute.assert_awaited_with("session_page", payload)
        assert [item.timestamp for item in session.events] == timestamps
    execute.return_value = {"sessions": [row]}
    summaries = asyncio.run(service.list_sessions(app_name=SCOPE["app_name"])).sessions
    assert len(summaries) == 1
    assert not summaries[0].events and not summaries[0].state
    assert summaries[0].user_id == SCOPE["user_id"]


def test_get_pages_in_reverse_with_one_snapshot_and_exact_remainder(store):
    service, execute = store
    events = [Event(author="user", timestamp=i).model_dump(mode="json") for i in range(20)]
    execute.side_effect = [
        dict(ROW, version=23, events=events[4:], before_version=8),
        dict(session_id=ROW["session_id"], version=23, events=events[1:4], before_version=5),
    ]
    config = GetSessionConfig(num_recent_events=19, after_timestamp=0)
    session = asyncio.run(service.get_session(**ARGS, config=config))
    assert [e.timestamp for e in session.events] == list(range(1, 20))
    payload = dict(session_id=ROW["session_id"], after_timestamp=0.0)
    assert [call.args for call in execute.await_args_list] == [
        ("session_page", dict(payload, num_recent_events=16)),
        ("session_page", dict(payload, num_recent_events=3, before_version=8, version=23)),
    ]


@pytest.mark.parametrize("bad", [
    {"version": 24}, {"session_id": "different"}, {"before_version": 8},
    {"before_version": -1}, {"before_version": True}, {"events": [{}]},
])
def test_invalid_continuations_do_not_return_a_partial_session(store, bad):
    service, execute = store
    events = [Event(author="user").model_dump(mode="json") for _ in range(16)]
    first = dict(ROW, version=23, events=events, before_version=8)
    execute.side_effect = [first, {**first, "before_version": None, **bad}]
    with pytest.raises(RuntimeError, match="Invalid session"):
        asyncio.run(service.get_session(**ARGS))
    assert execute.await_count == 2


def test_unbounded_or_unexpected_data_rejected(store):
    service, execute = store
    with pytest.raises(ValueError, match="timestamp"):
        config = GetSessionConfig(after_timestamp=float("nan"))
        asyncio.run(service.get_session(**ARGS, config=config))
    execute.assert_not_awaited()
    execute.return_value = dict(ROW, events=[Event(author="user", timestamp=2).model_dump()])
    for config in (GetSessionConfig(after_timestamp=3), GetSessionConfig(num_recent_events=0)):
        with pytest.raises(RuntimeError, match="page"):
            asyncio.run(service.get_session(**ARGS, config=config))


def test_missing_expired_conflicting_or_malformed_records(store):
    service, execute = store
    execute.return_value = {}
    assert asyncio.run(service.get_session(**ARGS)) is None
    asyncio.run(service.delete_session(**ARGS))
    execute.assert_awaited_with("session_delete", {"session_id": "lesson-2"})
    execute.return_value = {"conflict": True}
    with pytest.raises(AlreadyExistsError):
        asyncio.run(service.create_session(**ARGS))
    for invalid in [
        dict(ROW, version=True),
        dict(ROW, session_id="different"),
        dict(ROW, events=[{"sensitive": "must not appear"}]),
    ]:
        execute.return_value = invalid
        with pytest.raises(RuntimeError) as failure:
            asyncio.run(service.get_session(**ARGS))
        assert "sensitive" not in str(failure.value)


def test_cross_tenant_object_and_unmarked_session_rejected_before_dispatch(store):
    service, execute = store
    session = asyncio.run(service.create_session(**ARGS))
    execute.reset_mock()
    with identity_scope(replace(ACTOR, tenant_id=uuid4())), pytest.raises(PermissionError):
        asyncio.run(service.append_event(session, Event(author="user")))
    with pytest.raises(PermissionError):
        asyncio.run(service.append_event(Session(**SCOPE, id=session.id), Event(author="user")))
    for scope in [dict(SCOPE, user_id=str(uuid4())), dict(SCOPE, app_name="another_app")]:
        with pytest.raises(PermissionError):
            asyncio.run(service.list_sessions(**scope))
        with pytest.raises(PermissionError):
            asyncio.run(service.delete_session(**scope, session_id=session.id))
    execute.assert_not_awaited()


@pytest.mark.parametrize("sid", ["", "two words", "../x", "x" * 129])
def test_session_ids_rejected_before_dispatch(store, sid):
    service, execute = store
    with pytest.raises(ValueError):
        asyncio.run(service.create_session(**SCOPE, session_id=sid))
    execute.assert_not_awaited()


def test_concurrent_callbacks_use_successive_revisions(store):
    service, execute = store
    session = asyncio.run(service.create_session(**ARGS))
    versions = []

    async def append(op, body):
        versions.append(body["version"])
        await asyncio.sleep(0)
        return dict(ROW, version=body["version"] + 1)

    async def run():
        await asyncio.gather(
            *(service.append_event(session, Event(author=f"agent_{i}")) for i in range(3))
        )

    execute.side_effect = append
    asyncio.run(run())
    assert versions == [4, 5, 6] and len(session.events) == 3


def test_default_history_is_bounded_and_large_explicit_window_rejected(store):
    service, execute = store

    def page(op, payload):
        assert op == "session_page"
        high = payload.get("before_version", 4097)
        low = high - payload["num_recent_events"]
        if low < 1:
            pytest.fail("Read past the available history")
        return dict(ROW, version=4096, before_version=low if low > 1 else None, events=[
            {"author": "user", "id": str(i), "timestamp": 2.5} for i in range(low, high)
        ])

    execute.side_effect = page
    for config, size in [
        (None, 64), (GetSessionConfig(after_timestamp=1), 64),
        (GetSessionConfig(num_recent_events=256), 256),
    ]:
        execute.reset_mock()
        session = asyncio.run(service.get_session(**ARGS, config=config))
        assert [int(event.id) for event in session.events] == list(range(4097 - size, 4097))
        assert execute.await_count == size // 16
    execute.reset_mock()
    with pytest.raises(ValueError, match="256"):
        asyncio.run(service.get_session(**ARGS, config=GetSessionConfig(num_recent_events=257)))
    execute.assert_not_awaited()


@pytest.mark.parametrize("interruption", [
    asyncio.CancelledError(), PermissionError(), TimeoutError(),
])
def test_interrupted_history_discards_partial_state_and_retry_restarts(store, interruption):
    service, execute = store
    page = dict(ROW, version=42, before_version=27, events=[
        {"author": "user", "id": str(i)} for i in range(27, 43)
    ])
    execute.side_effect = [page, interruption, dict(ROW, version=43, state={"fresh": True})]
    with pytest.raises(type(interruption)):
        asyncio.run(service.get_session(**ARGS))
    retry = asyncio.run(service.get_session(**ARGS))
    assert retry.state == {"fresh": True} and retry.events == []
    assert execute.await_args_list[0].args == execute.await_args_list[2].args


def test_session_summary_page_rejects_overflow_and_duplicate_identifiers(store):
    service, execute = store
    for bad in ([ROW, ROW], [dict(ROW, session_id=str(i)) for i in range(101)], ["bad"]):
        execute.return_value = {"sessions": bad}
        with pytest.raises(RuntimeError, match="Invalid session"):
            asyncio.run(service.list_sessions(**SCOPE))
