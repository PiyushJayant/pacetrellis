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

from productivity_intelligence import session_store
from productivity_intelligence.identity import RequestIdentity, identity_scope
from productivity_intelligence.session_store import TenantSessionService

ACTOR = RequestIdentity(uuid4(), uuid4(), "user", "test", "member")
SCOPE = {"app_name": "productivity_intelligence", "user_id": str(ACTOR.subject_id)}
ARGS = {**SCOPE, "session_id": "lesson-2"}
ROW = dict(session_id="lesson-2", version=4, updated_at=2.5, state={}, events=[])


@pytest.fixture
def store(monkeypatch):
    execute = AsyncMock(return_value=ROW)
    monkeypatch.setattr(session_store, "execute", execute)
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
    execute.return_value = row
    for config, timestamps in [
        (None, [10, 20, 30]),
        (GetSessionConfig(after_timestamp=20), [20, 30]),
        (GetSessionConfig(num_recent_events=1, after_timestamp=10), [30]),
        (GetSessionConfig(num_recent_events=0), []),
    ]:
        session = asyncio.run(service.get_session(**ARGS, config=config))
        assert [item.timestamp for item in session.events] == timestamps
    execute.return_value = {"sessions": [row]}
    summaries = asyncio.run(service.list_sessions(app_name=SCOPE["app_name"])).sessions
    assert len(summaries) == 1
    assert not summaries[0].events and not summaries[0].state
    assert summaries[0].user_id == SCOPE["user_id"]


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
