"""Plan from synthetic snapshots without contacting calendar or model providers."""

from dataclasses import replace
from datetime import datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from productivity_intelligence import learning_api as api
from productivity_intelligence.identity import RequestIdentity, identity_scope

OWNER = RequestIdentity(uuid4(), uuid4(), "student", "issuer", "member")
REQUEST = {"goal_id": str(uuid4())}
PATH = "/api/learning/plan"
TASKS = [{"task_id": i, "title": f"Lesson {i}"} for i in (9, 4, 5)]
SNAPSHOT = {
    **REQUEST, "outcome": "Complete all lessons", "version": 3,
    "now": "2027-01-01T03:40:14Z", "deadline": "2027-01-03T13:00:00Z",
    "checks_left": 12, "timezone": "Asia/Kolkata", "work_hours": "09:00-18:00",
    "tasks": TASKS, "missing_ids": [], "busy": [],
}


@pytest.fixture
def service(monkeypatch):
    app = FastAPI()
    app.include_router(api.router)
    store = AsyncMock(return_value=SNAPSHOT)
    config = replace(api.settings, app_mode="full", auth_mode="identity_platform")
    monkeypatch.setattr(api, "settings", config)
    monkeypatch.setattr(api, "execute", store)
    with identity_scope(OWNER), TestClient(app) as client:
        yield client, store


def test_plan_requires_safe_browser_identifiers(service):
    client, store = service
    safe = 2**53 - 1
    store.return_value = dict(SNAPSHOT, version=safe, tasks=[dict(TASKS[0], task_id=safe)])
    result = client.post(PATH, json=REQUEST).json()
    assert result["version"] == result["slots"][0]["task_id"] == safe
    for change in ({"version": 2**53}, {"tasks": [dict(TASKS[0], task_id=2**53)]},
                   {"missing_ids": [2**53]}):
        store.return_value = SNAPSHOT | change
        assert client.post(PATH, json=REQUEST).status_code == 503


def test_overlap_order_daily_limit_and_deadline(service):
    client, store = service
    store.return_value = dict(SNAPSHOT, busy=[
        {"start": "2027-01-01T04:05:00Z", "end": "2027-01-01T04:35:12Z"},
        {"start": "2027-01-01T01:00:00Z", "end": "2027-01-01T04:15:00Z"},
        {"start": "2027-01-01T05:21:00Z", "end": "2027-01-01T05:45:00Z"},
    ])
    plan = client.post(PATH, json=dict(REQUEST, daily_limit=2)).json()
    store.assert_awaited_once_with("learning_inputs", REQUEST)
    assert plan["minutes_per_task"] == 45
    assert [s["task_id"] for s in plan["slots"]] == [9, 4, 5]
    assert [s["start"] for s in plan["slots"]] == [
        "2027-01-01T10:06:00+05:30", "2027-01-01T11:15:00+05:30", "2027-01-02T09:00:00+05:30",
    ]
    assert plan["slots"][0]["end"] == "2027-01-01T10:51:00+05:30"
    assert plan["blockers"] == [] and "busy" not in plan and "now" not in plan


def test_partial_last_minute_and_blocker_reporting(service):
    client, store = service
    store.return_value = dict(
        SNAPSHOT, deadline="2027-01-01T04:26:00Z", missing_ids=[99], checks_left=0,
    )
    plan = client.post(PATH, json=REQUEST).json()
    assert plan["slots"][0]["start"] == "2027-01-01T09:11:00+05:30"
    assert plan["slots"][0]["end"] == plan["deadline"]
    assert plan["missing_ids"] == [99] and plan["unscheduled_ids"] == [4, 5]
    assert plan["blockers"] == ["missing_task", "insufficient_capacity", "check_budget_exhausted"]
    store.return_value = dict(SNAPSHOT, deadline=SNAPSHOT["now"])
    late = client.post(PATH, json=REQUEST).json()
    assert late["blockers"] == ["overdue"] and late["slots"] == []
    assert late["unscheduled_ids"] == [9, 4, 5]
    store.return_value = dict(SNAPSHOT, deadline=SNAPSHOT["now"], tasks=[])
    assert client.post(PATH, json=REQUEST).json()["blockers"] == []


def test_planning_window_is_bounded_to_thirty_local_dates(service):
    client, store = service
    store.return_value = dict(
        SNAPSHOT, deadline="2030-01-01T12:00:00Z", work_hours="09:00-09:30",
    )
    plan = client.post(PATH, json=REQUEST).json()
    assert plan["horizon_end"] == "2027-01-31T00:00:00+05:30"
    assert plan["slots"] == [] and plan["blockers"] == ["insufficient_capacity"]


@pytest.mark.parametrize("now,expected", [
    ("2026-03-08T06:45:00Z", "2026-03-08T03:00:00-04:00"),
    ("2026-11-01T05:45:00Z", "2026-11-01T01:00:00-05:00"),
])
def test_dst_skips_invalid_or_reversed_local_windows(service, now, expected):
    client, store = service
    store.return_value = dict(
        SNAPSHOT, timezone="America/New_York", work_hours="01:00-04:00", now=now,
        tasks=TASKS[:1],
    )
    (slot,) = client.post(PATH, json=REQUEST).json()["slots"]
    assert slot["start"] == expected
    end, start = (datetime.fromisoformat(slot[field]) for field in ("end", "start"))
    assert end - start == timedelta(minutes=45)
    assert start >= datetime.fromisoformat(now)


@pytest.mark.parametrize("extra", [
    {"minutes_per_task": 14}, {"minutes_per_task": 181}, {"minutes_per_task": "15"},
    {"daily_limit": True}, {"daily_limit": 9}, {"daily_limit": 0},
    {"timezone": "UTC"}, {"tenant_id": str(uuid4())}, {"tasks": TASKS},
])
def test_deny_overrides_and_unbounded_parameters(service, extra):
    client, store = service
    assert client.post(PATH, json=REQUEST | extra).status_code == 422
    store.assert_not_awaited()


def test_unconfirmed_calendar_has_a_distinct_recovery_code(service):
    client, store = service
    store.return_value = {"unresolved_calendar": True}
    response = client.post(PATH, json=REQUEST)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "unresolved_calendar"
    store.return_value = {"error": "conflict"}
    response = client.post(PATH, json=REQUEST)
    assert response.status_code == 409
    assert "unresolved_calendar" not in response.text


def test_membership_and_private_snapshot_validation(service):
    client, store = service
    with identity_scope(replace(OWNER, role="viewer")):
        assert client.post(PATH, json=REQUEST).status_code == 403
    store.assert_not_awaited()
    store.side_effect = [
        PermissionError("secret"), {"error": "not_found"}, {"error": "conflict"},
        dict(SNAPSHOT, missing_ids=[9]), dict(SNAPSHOT, timezone="Mars/Base"),
        dict(SNAPSHOT, goal_id=str(uuid4())), dict(SNAPSHOT, work_hours="08:00-07:00"),
        dict(SNAPSHOT, busy=[{"start": SNAPSHOT["deadline"], "end": SNAPSHOT["now"]}]),
        api.StorageUnavailable("secret"),
    ]
    for code in (403, 404, 409, 503, 503, 503, 503, 503, 503):
        response = client.post(PATH, json=REQUEST)
        assert response.status_code == code and "secret" not in response.text
