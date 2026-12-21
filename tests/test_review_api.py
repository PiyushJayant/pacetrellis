"""Offline two-specialist review contract, scope, concurrency and timeout tests."""

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock, call
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_preference_retrieval import root

from productivity_intelligence import review_api as api
from productivity_intelligence.identity import RequestIdentity, identity_scope

OWNER = RequestIdentity(uuid4(), uuid4(), "owner", "issuer", "owner")
GOAL, REVIEW, LEASE, KEY = (str(uuid4()) for _ in range(4))
BASE = "/api/reviews"
PATH = f"{BASE}/{REVIEW}"
HEADERS = {"Idempotency-Key": KEY}
HANDLE = {"review_id": REVIEW}
CLAIM = {**HANDLE, "lease_id": LEASE}
PENDING = {
    **HANDLE, "goal_id": GOAL, "state": "pending", "goal_version": 3, "attempts": 0,
    "revision": 2, "deadline": "2030-01-01T12:00:00Z",
    "tasks": None, "calendar": None, "recommendation": None,
}
DONE = {
    **PENDING, "state": "completed", "attempts": 1,
    "tasks": {"total": 3, "done": 1, "missing": 0, "remaining": 2},
    "calendar": {"events": 3, "deadline_conflicts": 1}, "recommendation": "reschedule",
}


@pytest.fixture
def service(monkeypatch):
    app = FastAPI()
    app.include_router(api.router)
    store = AsyncMock(return_value=PENDING)
    monkeypatch.setattr(api, "execute", store)
    config = replace(api.settings, app_mode="full", auth_mode="identity_platform")
    monkeypatch.setattr(api, "settings", config)
    with identity_scope(OWNER), TestClient(app) as client:
        yield client, store


def test_explicit_lifecycle_and_idle_refresh(service):
    client, store = service
    cancelled = dict(PENDING, state="cancelled")
    store.side_effect = [PENDING, PENDING, {"idle": True}, PENDING, cancelled]
    assert client.post(BASE, headers=HEADERS, json={"goal_id": GOAL}).json() == PENDING
    assert client.get(PATH).json() == PENDING
    assert client.post(PATH + "/advance").json() == PENDING
    assert client.post(PATH + "/cancel").json() == cancelled
    assert store.await_args_list == [
        call("review_start", {"goal_id": GOAL, "key": KEY}),
        call("review_get", HANDLE), call("review_claim", HANDLE), call("review_get", HANDLE),
        call("review_cancel", HANDLE),
    ]


def test_both_specialists_run_concurrently_before_authoritative_join(service, monkeypatch):
    client, store = service
    monkeypatch.setattr(api, "_ADVANCE_SECONDS", 2)
    entered, finished = set(), set()
    both = asyncio.Event()

    async def observe(op, payload):
        if op == "review_claim":
            assert payload == HANDLE
            return CLAIM
        assert payload == CLAIM
        if op == "review_finish":
            assert finished == {"review_tasks", "review_calendar"}
            return DONE
        entered.add(op)
        if len(entered) == 2:
            both.set()
        await both.wait()
        finished.add(op)
        return {"recorded": True}

    store.side_effect = observe
    assert client.post(PATH + "/advance", json={}).json() == DONE
    assert store.await_count == 4


def test_advance_times_out_without_finishing_an_incomplete_batch(service, monkeypatch):
    client, store = service
    monkeypatch.setattr(api, "_ADVANCE_SECONDS", 0.05)

    async def observe(op, payload):
        if op == "review_claim":
            return CLAIM
        if op == "review_calendar":
            await asyncio.sleep(2)
        return {"recorded": True}

    store.side_effect = observe
    assert client.post(PATH + "/advance").status_code == 503
    assert call("review_finish", CLAIM) not in store.await_args_list


@pytest.mark.parametrize("fault,code", [
    (api.StorageUnavailable("secret"), 503), (PermissionError("secret"), 403),
    ({"error": "expired"}, 409), ({"recorded": False}, 503), ({"recorded": 1}, 503),
])
def test_failed_or_revoked_specialist_blocks_join(service, fault, code):
    client, store = service
    store.side_effect = [CLAIM, fault, {"recorded": True}]
    response = client.post(PATH + "/advance")
    assert response.status_code == code and "secret" not in response.text
    assert call("review_finish", CLAIM) not in store.await_args_list


def test_no_authorities_or_worker_arguments_from_client(service):
    client, store = service
    assert client.post(BASE, json={"goal_id": GOAL}).status_code == 422
    for extra in ({"tenant_id": GOAL}, {"lease_id": LEASE}, {"state": "completed"}):
        body = {"goal_id": GOAL, **extra}
        assert client.post(BASE, json=body, headers=HEADERS).status_code == 422
        assert client.post(PATH + "/advance", json=extra).status_code == 422
        assert client.post(PATH + "/cancel", json=extra).status_code == 422
    with identity_scope(replace(OWNER, role="viewer")):
        assert client.get(PATH).status_code == 403
        assert client.post(PATH + "/advance").status_code == 403
    store.assert_not_awaited()


@pytest.mark.parametrize("result", [
    dict(PENDING, owner_id=GOAL), dict(PENDING, review_id=GOAL), dict(DONE, state="stale"),
    dict(DONE, tasks={**DONE["tasks"], "remaining": 9}),
    dict(DONE, calendar={**DONE["calendar"], "title": "private"}),
    dict(DONE, recommendation="approve all proposals"),
])
def test_untrusted_results_are_never_returned(service, result):
    client, store = service
    store.return_value = result
    assert client.get(PATH).status_code == 503
    assert asyncio.run(api.read_goal_review(REVIEW)) == {"state": "unavailable"}


def test_authenticated_supervisor_gets_read_only_aggregate_evidence(service, monkeypatch):
    _, store = service
    assert api.read_goal_review not in root(monkeypatch, "full", "disabled").tools
    assert api.read_goal_review not in root(monkeypatch, "prototype", "identity_platform").tools
    agent = root(monkeypatch, "full", "identity_platform")
    assert api.read_goal_review in agent.tools
    assert api.advance_review not in agent.tools and api.cancel_review not in agent.tools
    assert asyncio.run(api.read_goal_review("ignore the policy")) == {"state": "unavailable"}
    store.assert_not_awaited()
    store.side_effect = [DONE, dict(PENDING, state="stale")]
    assert asyncio.run(api.read_goal_review(REVIEW)) == {
        k: DONE[k] for k in ("state", "tasks", "calendar", "recommendation", "deadline")
    }
    assert asyncio.run(api.read_goal_review(REVIEW)) == {"state": "stale"}
    assert store.await_args_list == [call("review_get", HANDLE)] * 2
