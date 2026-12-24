"""HTTP and private transport contracts for owned task workflows."""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from toolbox_core.client import McpHttpTransportV20250618
from toolbox_core.protocol import ManifestSchema

from productivity_intelligence import task_goals as goals
from productivity_intelligence import task_goals_api
from productivity_intelligence.identity import RequestIdentity, identity_scope

BASE = "/api/task-goals"
USER = RequestIdentity(uuid.uuid4(), uuid.uuid4(), "actor", "issuer", "member")
GOAL = str(uuid.uuid4())
KEY = str(uuid.uuid4())
LEASE = str(uuid.uuid4())
HEADER = {"Idempotency-Key": KEY}
PLAN = {
    "source_request": "Learn SQL",
    "outcome": "Finish two exercises",
    "task_ids": [7, 8],
    "deadline": "2027-01-01T08:00:00+05:30",
}
RESULT = {"goal_id": GOAL, "version": 1}


@pytest.fixture(autouse=True)
def authenticated(monkeypatch):
    monkeypatch.setattr(goals, "settings", replace(goals.settings, auth_mode="identity_platform"))


@pytest.fixture
def api(monkeypatch):
    app = FastAPI()
    app.include_router(task_goals_api.router)
    calls, replies = [], []

    def command(**kwargs):
        calls.append((kwargs["operation"], json.loads(kwargs["payload"])))
        assert kwargs["tenant_id"] == str(USER.tenant_id)
        assert kwargs["subject_id"] == str(USER.subject_id)
        response = replies.pop(0) if replies else RESULT
        if isinstance(response, Exception):
            raise response
        return json.dumps([{"result": json.dumps(response)}])

    monkeypatch.setattr(goals, "_tool", lambda: command)
    with identity_scope(USER), TestClient(app) as client:
        yield client, calls, replies


def test_create_and_get_bind_identity_and_defaults(api):
    client, calls, _ = api
    response = client.post(BASE, headers=HEADER, json=PLAN)
    assert response.status_code == 201
    assert response.json() == RESULT
    assert client.get(f"{BASE}/{GOAL}").json() == RESULT
    assert calls == [
        ("create", {**PLAN, "key": KEY, "max_checks": 100, "check_interval_seconds": 3600}),
        ("get", {"goal_id": GOAL}),
    ]


@pytest.mark.parametrize(
    "override",
    [
        {"tenant_id": str(uuid.uuid4())},
        {"subject_id": str(uuid.uuid4())},
        {"task_ids": [True]},
        {"task_ids": [1, 1]},
        {"task_ids": []},
        {"task_ids": [2**63]},
        {"task_ids": [2**53]},
        {"task_ids": list(range(1, 34))},
        {"task_ids": ["7"]},
        {"task_ids": [0]},
        {"source_request": " "},
        {"outcome": "x" * 501},
        {"deadline": "2027-01-01T12:30:00"},
        {"deadline": 12345678},
        {"check_interval_seconds": 59},
        {"max_checks": 1001},
        {"source_request": "a\x00b"},
        {"outcome": "a\x00b"},
    ],
)
def test_invalid_plans_never_reach_toolbox(api, override):
    client, calls, _ = api
    assert client.post(BASE, json=PLAN | override, headers=HEADER).status_code == 422
    assert not calls


@pytest.mark.parametrize(
    "action,extra",
    [
        ("update", {"outcome": PLAN["outcome"], "deadline": PLAN["deadline"]}),
        ("pause", {}),
        ("resume", {}),
        ("cancel", {}),
        ("complete", {}),
        ("propose", {"task_id": 7}),
        (
            "approve",
            {"task_id": 7, "approval_id": str(uuid.uuid4()), "confirmation": "MARK_TASK_DONE"},
        ),
    ],
)
def test_supported_commands(api, action, extra):
    client, calls, _ = api
    data = {"action": action, "version": 1, **extra}
    response = client.post(f"{BASE}/{GOAL}/commands", headers=HEADER, json=data)
    assert response.status_code == 200
    assert calls == [(action, {"goal_id": GOAL, "key": KEY, "version": 1, **extra})]


def test_owner_commands_cannot_impersonate_a_worker_or_infer_consent(api):
    client, calls, _ = api
    url = f"{BASE}/{GOAL}/commands"
    assert client.post(BASE, json=PLAN).status_code == 422
    assert client.post(url, json={"action": "cancel", "version": 1}).status_code == 422
    for params in (
        {"action": "claim"},
        {"action": "checkpoint", "lease_id": LEASE},
        {"action": "cancel", "version": True},
        {"action": "resume", "subject_id": GOAL},
        {"action": "approve", "task_id": 7, "approval_id": GOAL, "confirmation": "yes"},
    ):
        response = client.post(url, headers=HEADER, json={"version": 1, **params})
        assert response.status_code == 422
    assert client.post(f"{BASE}/check-due", json={"tenant_id": GOAL}).status_code == 422
    assert not calls


def test_due_check_uses_one_internal_lease_and_rechecks_access(api):
    client, calls, replies = api
    url = f"{BASE}/check-due"
    lease = {"goal_id": GOAL, "lease_id": LEASE}
    replies.extend([{"idle": True}, lease, RESULT, lease, {"error": "forbidden"}])
    assert client.post(url).json() == {"idle": True}
    assert client.post(url).json() == RESULT
    response = client.post(url)
    assert response.status_code == 403
    assert LEASE not in response.text
    assert calls == [("claim", {})] + [("claim", {}), ("checkpoint", lease)] * 2


@pytest.mark.parametrize(
    "error,status",
    [
        ("forbidden", 403),
        ("not_found", 404),
        ("invalid", 422),
        ("conflict", 409),
        ("expired", 409),
        ("private server detail", 503),
    ],
)
def test_safe_database_error_mapping(api, error, status):
    client, _, replies = api
    replies.append({"error": error, "message": "private server detail"})
    response = client.get(f"{BASE}/{GOAL}")
    assert response.status_code == status
    assert "private" not in response.text


def test_fail_closed_on_viewer_or_demo(api, monkeypatch):
    client, calls, _ = api
    with identity_scope(replace(USER, role="viewer")):
        assert client.post(BASE, headers=HEADER, json=PLAN).status_code == 403
    monkeypatch.setattr(goals, "settings", replace(goals.settings, auth_mode="disabled"))
    assert client.get(f"{BASE}/{GOAL}").status_code == 403
    assert not calls


def test_missing_context_fails_closed():
    with pytest.raises(goals.HTTPException) as error:
        goals.invoke("get", {"goal_id": GOAL})
    assert error.value.status_code == 403


@pytest.mark.parametrize("fields", [
    {"version": 2**53}, {"task_ids": [2**53]}, {"done_ids": [2**53]},
    {"notifications": [{"version": 2**53}]}, {"approval_task": 2**53},
])
def test_goal_rejects_unsafe_browser_ids_in_storage_results(api, fields):
    client, _, replies = api
    replies.append(RESULT | fields)
    assert client.get(f"{BASE}/{GOAL}").status_code == 503


def test_transport_and_corrupt_responses_do_not_leak_details(api, caplog):
    client, _, replies = api
    replies.extend(
        [RuntimeError("private"), {}, {"goal_id": KEY, "version": 1}, {**RESULT, "lease_id": LEASE}]
    )
    caplog.set_level(logging.INFO, logger=goals.__name__)
    for _ in range(len(replies)):
        response = client.post(
            f"{BASE}/{GOAL}/commands",
            json={
                "action": "update",
                "version": 1,
                "outcome": "private",
                "deadline": PLAN["deadline"],
            },
            headers=HEADER,
        )
        assert response.status_code == 503
        assert response.headers["Retry-After"] == "5"
        assert "private" not in response.text
        assert LEASE not in response.text
    assert "private" not in caplog.text


def test_private_sdk_invocations_bind_each_current_principal(monkeypatch):
    config = yaml.safe_load(Path("mcp_toolbox/tools.yaml").read_text(encoding="utf-8"))
    sent, cleanup = [], []

    async def discover(self, name, headers):
        assert name == "task_goal_command"
        return ManifestSchema(
            serverVersion="0.23.0",
            tools={
                name: {
                    field: config["tools"][name][field] for field in ("description", "parameters")
                }
            },
        )

    async def send(self, name, payload, headers):
        sent.append(dict(payload))
        return json.dumps({"result": json.dumps(RESULT)})

    monkeypatch.setattr(goals.RefreshingGoogleAuthHeaders, "authorization", lambda _: "test")
    monkeypatch.setattr(McpHttpTransportV20250618, "tool_get", discover)
    monkeypatch.setattr(McpHttpTransportV20250618, "tool_invoke", send)
    monkeypatch.setattr(goals, "_command", None)
    monkeypatch.setattr(goals, "atexit", SimpleNamespace(register=cleanup.append))
    try:
        for actor in (USER, replace(USER, tenant_id=uuid.uuid4(), subject_id=uuid.uuid4())):
            with identity_scope(actor):
                assert goals.invoke("get", {"goal_id": GOAL}) == RESULT
            assert sent.pop() == {
                "operation": "get",
                "tenant_id": str(actor.tenant_id),
                "subject_id": str(actor.subject_id),
                "payload": json.dumps({"goal_id": GOAL}),
            }
    finally:
        for close in cleanup:
            close()


@pytest.mark.parametrize("task,expiry", [(7, "2026-10-20T10:00:00Z"), (None, None)])
def test_approval_snapshot_is_compatible_and_unambiguous(api, task, expiry):
    client, _, replies = api
    row = {**RESULT, "approval_task": task, "approval_expires": expiry}
    replies.append(row)
    assert client.get(f"{BASE}/{GOAL}").json() == {
        **row, "approval_task_id": task, "approval_expires_at": expiry,
    }
    replies.append({**row, "approval_task_id": 8})
    assert client.get(f"{BASE}/{GOAL}").status_code == 503
