"""Authenticated ADK and console boundaries. All provider calls are replaced."""

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from google.adk.agents import LlmAgent
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import InMemoryRunner
from google.genai import types
from test_release_postgres import OWNER, TENANT, operational_database
from test_task_goals_postgres import call, key, plan, scalar, task

from productivity_intelligence import booking_api as api
from productivity_intelligence import learning_api, runtime_store
from productivity_intelligence.identity import RequestIdentity, identity_scope

ACTOR = RequestIdentity(UUID(TENANT), UUID(OWNER), "user", "issuer", "member")
BASE = "/api/bookings"
CHAT = {"title": "Read", "date": "2031-03-04", "time": "10:00"}
ID = str(uuid4())
PENDING = {
    "booking_id": ID,
    "title": "Read",
    "description": "",
    "timezone": "Asia/Kolkata",
    "duration_minutes": 60,
    "start": "2031-03-04T04:30:00Z",
    "study": None,
    "state": "pending",
    "event_id": None,
    "expires_at": "2031-03-04T04:00:00Z",
}


@pytest.fixture
def client(monkeypatch):
    config = replace(
        api.settings,
        auth_mode="identity_platform",
        app_mode="full",
        default_timezone="Asia/Kolkata",
    )
    for module in (api, learning_api):
        monkeypatch.setattr(module, "settings", config)
    app = FastAPI()
    app.include_router(api.router)
    app.include_router(learning_api.router)
    with identity_scope(ACTOR), TestClient(app) as http:
        yield http


@pytest.fixture
def store(monkeypatch):
    fake = AsyncMock(return_value=PENDING)
    monkeypatch.setattr(api, "execute", fake)
    return fake


def test_study_identifiers_round_trip_without_precision_loss(client, store):
    safe = 2**53 - 1
    study = dict(goal_id=str(uuid4()), version=safe, task_id=safe)
    store.return_value = {"bookings": [dict(PENDING, study=study)]}
    assert client.get(BASE).json()["bookings"][0]["study"] == study
    for field in ("task_id", "version"):
        unsafe = study | {field: 2**53}
        store.return_value = {"bookings": [dict(PENDING, study=unsafe)]}
        assert client.get(BASE).status_code == 503
        body = dict(unsafe, title="Read", start=PENDING["start"], timezone="Asia/Kolkata")
        assert client.post(BASE + "/study", json=body).status_code == 422


@pytest.mark.parametrize("fail", [False, True])
def test_adk_proposes_only_even_if_store_fails(client, store, fail):
    if fail:
        store.side_effect = RuntimeError("private transport failure")
    writes = []
    turns = []

    def create_event(title: str, date: str, time: str) -> str:
        """A raw calendar write should never run."""
        writes.append(title)
        return "created"

    class FakeModel(BaseLlm):
        async def generate_content_async(self, llm_request, stream=False):
            turns.append(1)
            assert len(turns) <= 2
            part = (
                types.Part.from_function_call(name="create_event", args=CHAT)
                if len(turns) == 1
                else types.Part(text="Review the proposal")
            )
            yield LlmResponse(content=types.Content(role="model", parts=[part]))

    async def run():
        runner = InMemoryRunner(
            app_name="booking_test",
            agent=LlmAgent(
                name="calendar",
                model=FakeModel(model="offline"),
                tools=[create_event],
                before_tool_callback=api.propose_event,
            ),
        )
        try:
            user = str(ACTOR.subject_id)
            session = await runner.session_service.create_session(
                app_name="booking_test", user_id=user
            )
            replies = [
                part.response
                async for event in runner.run_async(
                    user_id=user,
                    session_id=session.id,
                    new_message=types.Content(role="user", parts=[types.Part(text="Book it")]),
                )
                for part in event.get_function_responses()
            ]
            assert len(replies) == 1
            assert replies[0]["status"] == ("blocked" if fail else "approval_required")
            assert "private" not in str(replies)
        finally:
            await runner.close()

    asyncio.run(run())
    assert not writes
    store.assert_awaited_once_with(
        "learning_booking_propose",
        {
            "title": "Read",
            "description": "",
            "timezone": "Asia/Kolkata",
            "duration_minutes": 60,
            "start": "2031-03-04T04:30:00+00:00",
        },
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"time": "01:30", "date": "2027-11-07"},
        {"time": "02:30", "date": "2027-03-14"},
        {"date": "2027-02-29"},
        {"owner_id": OWNER},
        {"duration_minutes": True},
        {"confirmation": "BOOK_EVENT"},
        {"duration_minutes": 0},
        {"duration_minutes": 1441},
    ],
)
def test_untrusted_or_ambiguous_calendar_time_never_writes(client, store, monkeypatch, changes):
    monkeypatch.setattr(api, "settings", replace(api.settings, default_timezone="America/New_York"))
    tool = SimpleNamespace(name="create_event")
    assert asyncio.run(api.propose_event(tool, CHAT | changes, None))["status"] == "blocked"
    store.assert_not_awaited()


def test_consent_is_exact_and_cannot_be_reassigned(client, store):
    url = f"{BASE}/{ID}/approve"
    body = {"confirmation": "BOOK_EVENT"}
    headers = {"Idempotency-Key": key()}
    assert client.post(url, json=body).status_code == 422
    for bad in ({"confirmation": "APPROVE"}, body | {"start": "another time"}):
        assert client.post(url, headers=headers, json=bad).status_code == 422
    with identity_scope(replace(ACTOR, role="viewer")):
        assert client.get(BASE).status_code == 403
        assert client.post(url, headers=headers, json=body).status_code == 403
    store.assert_not_awaited()
    store.side_effect = [
        {"bookings": [dict(PENDING, secret="private")]},
        {"bookings": [dict(PENDING, state="declined")]},
        {"error": "conflict"},
        {"error": "expired"},
        PermissionError("private"),
        dict(PENDING, state="approved", event_id=1, booking_id=key()),
        dict(PENDING, state="declined"),
    ]
    assert client.get(BASE).status_code == client.get(BASE).status_code == 503
    for status in (409, 409, 403, 503):
        result = client.post(url, headers=headers, json=body)
        assert result.status_code == status and "private" not in result.text
    declined = client.post(
        f"{BASE}/{ID}/decline", headers=headers, json={"confirmation": "DECLINE"}
    )
    assert declined.status_code == 200 and declined.json()["event_id"] is None


@pytest.mark.postgres
def test_console_preview_consent_and_retry_through_owner_sql(client, monkeypatch):
    with operational_database() as db:
        # Keep the first slot stable at 09:00 tomorrow independent of clock rollover.
        tomorrow = datetime.now(UTC).date() + timedelta(days=1)
        body = dict(plan(task(db)), key=key(), deadline=f"{tomorrow}T18:00:00Z")
        goal = call(db, "create", body)
        db.cursor().execute(
            "INSERT INTO events(tenant_id,created_by_subject_id,title,date,time,duration_minutes) "
            "VALUES(%s,%s,'Busy',%s,'00:00',1440)",
            (TENANT, OWNER, tomorrow - timedelta(days=1)),
        )
        db.commit()

        def invoke(*, tenant_id, subject_id, operation, payload):
            assert tenant_id == TENANT and subject_id == OWNER
            db.cursor().execute("SET LOCAL ROLE productivity_app")
            row = scalar(
                db,
                "SELECT learning_command(%s,%s,%s,%s::jsonb)",
                (tenant_id, subject_id, operation, payload),
            )
            db.commit()
            return json.dumps([{"result": json.dumps(row)}])

        monkeypatch.setattr(runtime_store, "_tools", {"learning_command": invoke})
        request = {"goal_id": goal["goal_id"]}
        assert client.post("/api/learning/plan", json=request).status_code == 409
        event, = client.get(BASE + "/legacy").json()["events"]
        resolve = BASE + f"/legacy/{event['event_id']}/resolve"
        data = dict(confirmation="CONFIRM_TIMEZONE", timezone="UTC", start=event["wall_time"]+"Z")
        assert client.post(resolve, json=data).status_code == 422
        data["version"] = event["version"]
        assert client.post(resolve, json=dict(data, version=True)).status_code == 422
        stale = dict(data, version=event["version"] + 1)
        assert client.post(resolve, json=stale).status_code == 409
        for change in ({"timezone": "Unknown/Zone"}, {"start": event["wall_time"]},
                       {"start": event["wall_time"]+"+05:30"}, {"confirmation": "ok"}):
            assert client.post(resolve, json=data | change).status_code == 422
        assert client.post(resolve, json=data).json() == {
            "resolved": True, "event_id": event["event_id"],
        }
        assert client.get(BASE + "/legacy").json()["events"] == []
        preview = client.post("/api/learning/plan", json=request).json()
        (slot,) = preview["slots"]
        proposed = request | {
            "version": preview["version"],
            "title": slot["title"],
            "task_id": slot["task_id"],
            "start": slot["start"],
            "timezone": preview["timezone"],
        }
        for changes in ({"title": "forged"}, {"version": 100}, {"timezone": "Asia/Kolkata"}):
            assert client.post(BASE + "/study", json=proposed | changes).status_code == 409
        result = client.post(BASE + "/study", json=proposed)
        assert result.status_code == 200, result.text
        assert result.json()["state"] == "pending"
        assert client.get(BASE).json() == {"bookings": [result.json()]}
        assert scalar(db, "SELECT count(*) FROM events") == 1
        url = f"{BASE}/{result.json()['booking_id']}/approve"
        headers = {"Idempotency-Key": key()}
        booking = {"confirmation": "BOOK_EVENT"}
        first = client.post(url, json=booking, headers=headers)
        assert first.status_code == 200, first.text
        assert first.json()["state"] == "approved"
        assert client.post(url, json=booking, headers=headers).json() == first.json()
        assert client.get(BASE).json() == {"bookings": []}
        assert scalar(db, "SELECT count(*) FROM events") == 2
        assert (
            scalar(db, "SELECT count(*) FROM events WHERE analytics_subject_token IS NOT NULL") == 1
        )
        assert (
            scalar(db, "SELECT count(*) FROM activity_events WHERE event_type='event_scheduled'")
            == 2
        )


@pytest.mark.parametrize("receipt", [
    None, {}, {"event_id": True, "resolved": True}, {"event_id": 1, "resolved": 1},
    {"event_id": 2, "resolved": True}, {"event_id": 1, "resolved": True, "secret": "private"},
])
def test_incomplete_or_inexact_resolution_never_claims_success(client, store, receipt):
    store.return_value = receipt
    result = client.post(BASE + "/legacy/1/resolve", json={
        "confirmation": "CONFIRM_TIMEZONE", "timezone": "UTC", "version": 1,
        "start": "2031-03-04T04:30:00Z",
    })
    assert result.status_code == 503 and "private" not in result.text
