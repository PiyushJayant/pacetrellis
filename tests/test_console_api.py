from dataclasses import replace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from productivity_intelligence import console_api, identity


@pytest.fixture
def client(monkeypatch):
    settings = replace(identity.settings, app_mode="full", auth_mode="identity_platform")
    actor = identity.RequestIdentity(uuid4(), uuid4(), "user", "issuer", "member")
    for module in (identity, console_api):
        monkeypatch.setattr(module, "settings", settings)
    monkeypatch.setattr(identity._verifier, "verify", lambda _token: actor)
    monkeypatch.setattr(identity.membership_store, "authorize", lambda **_kwargs: "member")
    app = FastAPI()
    app.middleware("http")(identity.identity_middleware)
    app.include_router(console_api.router)
    return TestClient(app)


def test_untrusted_requests_can_only_read_the_static_shell(client):
    for path in ("/console", "/console/console.css", "/console/console.js"):
        result = client.get(path)
        assert result.status_code == 200
        policy = result.headers["Content-Security-Policy"]
        assert "frame-ancestors 'none'" in policy and "unsafe-inline" not in policy
        assert "connect-src 'self'" in policy
        assert "no-store" in result.headers["Cache-Control"]
        assert client.post(path).status_code == 401
    for path in (
        "/console/private", "/console/config.py", "/api/console/overview", "/api/console/tasks",
    ):
        assert client.get(path).status_code == 401


def test_overview_validates_projection_and_requires_current_membership(client, monkeypatch):
    headers = {"Authorization": "Bearer valid"}
    stamp = "2030-01-02T15:00:00Z"
    row = dict(
        goal_id=str(uuid4()), run_id=None, version=1, outcome="Learn SQL", state="active",
        deadline=stamp, done_count=1, total=3, blocker=None, checks_left=5,
    )
    path = "/api/console/overview"

    async def execute(op, params):
        assert op == "console_overview" and params == {}
        return {"updated_at": stamp, "goals": [row]}

    monkeypatch.setattr(console_api, "execute", execute)
    result = client.get(path, headers=headers)
    assert result.status_code == 200 and result.json()["goals"][0]["done_count"] == 1
    assert "no-store" in result.headers["Cache-Control"]
    row["source_request"] = "do not echo this text"
    rejected = client.get(path, headers=headers)
    assert rejected.status_code == 503 and "echo" not in rejected.text
    monkeypatch.setattr(identity.membership_store, "authorize", lambda **_kwargs: "viewer")
    assert client.get(path, headers=headers).status_code == 403


def test_open_tasks_rejects_scope_overrides_and_validates_cursor(client, monkeypatch):
    path = "/api/console/tasks"
    headers = {"Authorization": "Bearer valid"}
    rows = [
        {"task_id": i, "title": f"Task {i}", "status": "pending"} for i in range(21, 0, -1)
    ]
    calls = []

    async def execute(op, params):
        calls.append((op, params))
        if params == {"before_id": 2}:
            return {"tasks": rows[-1:], "next_before_id": None}
        return {"tasks": rows[:20], "next_before_id": 2}

    monkeypatch.setattr(console_api, "execute", execute)
    first = client.get(path, headers=headers)
    assert first.status_code == 200 and first.json() == {"tasks": rows[:20], "next_before_id": 2}
    assert "no-store" in first.headers["Cache-Control"]
    assert client.get(path + "?before_id=2", headers=headers).json() == {
        "tasks": rows[-1:], "next_before_id": None,
    }
    for key in ("tenant_id", "subject_id", "owner_id", "limit"):
        assert client.get(path, headers=headers, params={key: 1}).status_code == 422
    for invalid in (0, -1, 2**53, "not-a-number"):
        assert client.get(path, headers=headers, params={"before_id": invalid}).status_code == 422
    monkeypatch.setattr(identity.membership_store, "authorize", lambda **_kwargs: "viewer")
    assert client.get(path, headers=headers).status_code == 403
    assert calls == [("console_tasks", {}), ("console_tasks", {"before_id": 2})]


def test_open_tasks_fails_closed_on_unexpected_storage_results(client, monkeypatch):
    path = "/api/console/tasks?before_id=10"
    headers = {"Authorization": "Bearer valid"}
    row = {"task_id": 9, "title": "Sensitive title", "status": "pending"}
    payload = {}

    async def execute(op, params):
        return payload

    monkeypatch.setattr(console_api, "execute", execute)
    for rows, cursor in (
        ([dict(row, owner_id="private")], None), ([dict(row, status="done")], None),
        ([dict(row, task_id=10)], None), ([row, row], None),
        ([dict(row, task_id=8), row], None), ([row], 9), ([], 7),
    ):
        payload.update(tasks=rows, next_before_id=cursor)
        rejected = client.get(path, headers=headers)
        assert rejected.status_code == 503 and "Sensitive" not in rejected.text

    async def revoked(op, params):
        raise PermissionError

    monkeypatch.setattr(console_api, "execute", revoked)
    assert client.get(path, headers=headers).status_code == 403
