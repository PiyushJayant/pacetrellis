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
    for path in ("/console/private", "/console/config.py", "/api/console/overview"):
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
