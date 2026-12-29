"""HTTP policy tests for the private task workflow operations."""

from dataclasses import replace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pacetrellis import workflows_api as workflows
from pacetrellis.identity import RequestIdentity, identity_scope

OWNER = RequestIdentity(uuid4(), uuid4(), "owner", "issuer", "owner")
GOAL, RUN, LEASE, KEY = (str(uuid4()) for _ in range(4))
BASE = "/api/workflows"
PATH = f"{BASE}/{RUN}"
HEADERS = {"Idempotency-Key": KEY}
STEPS = [
    {"task_id": 3, "depends_on": [1, 2]},
    {"task_id": 1},
    {"task_id": 2},
]
PLAN = {"goal_id": GOAL, "steps": STEPS}
SNAPSHOT = {"run_id": RUN, "goal_id": GOAL, "state": "active", "version": 1, "steps": STEPS}
CLAIM = {"run_id": RUN, "lease_id": LEASE, "task_ids": [1, 2]}


@pytest.fixture
def api(monkeypatch):
    app = FastAPI()
    app.include_router(workflows.router)
    calls, replies = [], []

    async def execute(operation, payload):
        calls.append((operation, payload))
        result = replies.pop(0) if replies else SNAPSHOT
        if isinstance(result, Exception):
            raise result
        return result

    settings = replace(workflows.settings, app_mode="full", auth_mode="identity_platform")
    monkeypatch.setattr(workflows, "settings", settings)
    monkeypatch.setattr(workflows, "execute", execute)
    with identity_scope(OWNER), TestClient(app) as client:
        yield client, calls, replies


def test_start_unordered_dependencies_get_and_retry_are_typed(api):
    client, calls, _ = api
    created = client.post(BASE, json=PLAN, headers=HEADERS)
    assert created.status_code == 201 and created.json() == SNAPSHOT
    assert client.get(PATH).json() == SNAPSHOT
    assert client.post(f"{PATH}/retry", json={"version": 2}, headers=HEADERS).json() == SNAPSHOT
    assert calls == [
        ("workflow_start", {
            "key": KEY, "goal_id": GOAL, "max_attempts": 3, "max_parallel": 2,
            "steps": [{"depends_on": [], **step} for step in STEPS],
        }),
        ("workflow_get", {"run_id": RUN}),
        ("workflow_retry", {"run_id": RUN, "key": KEY, "version": 2}),
    ]


@pytest.mark.parametrize("change", [
    {"steps": []},
    {"steps": [{"task_id": i} for i in range(1, 34)]},
    {"steps": [{"task_id": True}]},
    {"steps": [{"task_id": 2**63}]},
    {"steps": [{"task_id": 2**53}]},
    {"steps": [{"task_id": 1, "depends_on": [1]}]},
    {"steps": [{"task_id": 1, "depends_on": [2]}]},
    {"steps": [{"task_id": 1, "depends_on": [2, 2]}, {"task_id": 2}]},
    {"steps": [{"task_id": 1}, {"task_id": 1}]},
    {"steps": [{"task_id": 1, "depends_on": [2]}, {"task_id": 2, "depends_on": [1]}]},
    {"steps": [{"task_id": 1, "operation": "delete_task"}]},
    {"steps": [{"task_id": 1, "depends_on": ["3"]}, {"task_id": 3}]},
    {"max_attempts": 6}, {"max_attempts": 0}, {"max_parallel": 5}, {"max_parallel": False},
    {"subject_id": str(OWNER.subject_id)}, {"tenant_id": GOAL}, {"lease_id": LEASE},
])
def test_invalid_graph_or_authority_never_reaches_private_command(api, change):
    client, calls, _ = api
    assert client.post(BASE, json=PLAN | change, headers=HEADERS).status_code == 422
    assert calls == []


def test_required_keys_and_prohibited_client_worker_fields(api):
    client, calls, _ = api
    assert client.post(BASE, json=PLAN).status_code == 422
    assert client.post(f"{PATH}/retry", json={"version": 1}).status_code == 422
    assert client.post(f"{PATH}/retry", json={"version": True}, headers=HEADERS).status_code == 422
    assert client.post(f"{PATH}/advance", json=CLAIM).status_code == 422
    assert not calls


def test_advance_uses_only_current_server_lease_or_returns_idle_snapshot(api):
    client, calls, replies = api
    replies.extend([CLAIM, SNAPSHOT, {"idle": True}, SNAPSHOT])
    assert client.post(f"{PATH}/advance").json() == SNAPSHOT
    assert client.post(f"{PATH}/advance").json() == SNAPSHOT
    assert calls == [
        ("workflow_claim", {"run_id": RUN}),
        ("workflow_finish", {"run_id": RUN, "lease_id": LEASE}),
        ("workflow_claim", {"run_id": RUN}),
        ("workflow_get", {"run_id": RUN}),
    ]


@pytest.mark.parametrize("reply,status", [
    (PermissionError("private"), 403),
    (workflows.StorageUnavailable("private"), 503),
    ({"error": "invalid"}, 422),
    ({"error": "conflict"}, 409),
    ({"error": "not_found"}, 404),
    ({"error": "private"}, 503),
    (SNAPSHOT | {"steps": [CLAIM]}, 503),
    (SNAPSHOT | {"run_id": GOAL}, 503),
    (SNAPSHOT | {"version": False}, 503),
    (SNAPSHOT | {"version": 2**53}, 503),
    (SNAPSHOT | {"steps": [{"task_id": 2**53}]}, 503),
    (SNAPSHOT | {"steps": [{"task_id": 1, "depends_on": [2**53]}]}, 503),
])
def test_recheck_authority_and_avoid_returning_transport_details(api, reply, status):
    client, _, replies = api
    replies.extend([CLAIM, reply])
    response = client.post(f"{PATH}/advance")
    assert response.status_code == status
    assert LEASE not in response.text and "private" not in response.text


@pytest.mark.parametrize("change", [
    {"lease_id": "invalid"}, {"run_id": GOAL}, {"task_ids": [1, 1]}, {"task_ids": [True]},
    {"task_ids": []}, {"task_ids": list(range(1, 6))},
])
def test_inconsistent_claim_is_never_finalized(api, change):
    client, calls, replies = api
    replies.append(CLAIM | change)
    assert client.post(f"{PATH}/advance").status_code == 503
    assert calls == [("workflow_claim", {"run_id": RUN})]


def test_unauthorized_and_disabled_mode_denied_before_storage(api, monkeypatch):
    client, calls, _ = api
    with identity_scope(replace(OWNER, role="viewer")):
        assert client.get(PATH).status_code == 403
    monkeypatch.setattr(workflows, "settings", replace(workflows.settings, auth_mode="disabled"))
    assert client.post(f"{PATH}/advance").status_code == 403
    assert not calls


def test_workflow_get_accepts_optional_step_titles_and_rejects_oversized(api):
    client, _, replies = api
    titled_steps = [
        {"task_id": 1, "depends_on": [], "title": "x" * 180},
        {"task_id": 2, "depends_on": [1], "title": None},
    ]
    titled = {**SNAPSHOT, "steps": titled_steps}
    replies.append(titled)
    ok = client.get(PATH)
    assert ok.status_code == 200
    assert ok.json()["steps"][0]["title"] == "x" * 180
    assert ok.json()["steps"][1]["title"] is None

    replies.append(titled)
    created = client.post(BASE, json=PLAN, headers=HEADERS)
    assert created.status_code == 201 and created.json()["steps"][0]["title"] == "x" * 180

    replies.append(titled)
    retried = client.post(f"{PATH}/retry", json={"version": 1}, headers=HEADERS)
    assert retried.status_code == 200 and retried.json()["steps"][0]["title"] == "x" * 180

    replies.extend([CLAIM, titled])
    advanced = client.post(f"{PATH}/advance")
    assert advanced.status_code == 200 and advanced.json()["steps"][0]["title"] == "x" * 180

    for bad_title in ("x" * 181, 42):
        bad_step = [{"task_id": 1, "depends_on": [], "title": bad_title}]
        replies.append({**SNAPSHOT, "steps": bad_step})
        assert client.get(PATH).status_code == 503
