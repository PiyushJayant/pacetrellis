from dataclasses import replace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from productivity_intelligence import watch_api as watch
from productivity_intelligence.identity import RequestIdentity, identity_scope

USER = RequestIdentity(uuid4(), uuid4(), "subject", "issuer", "member")
BASE = "/api/watches"
RULE = {"confirmation": "SUBSCRIBE", "timezone": "Asia/Kolkata"}


@pytest.fixture
def api(monkeypatch):
    app = FastAPI()
    app.include_router(watch.router)
    calls, errors = [], []

    async def execute(op, args):
        calls.append((op, args))
        if errors:
            raise errors.pop(0)
        if op == "watch_inbox":
            return {"notifications": [], "tenant_id": "sensitive"}
        return {"subscriptions": []}

    monkeypatch.setattr(watch, "execute", execute)
    configured = replace(watch.settings, app_mode="full", auth_mode="identity_platform")
    monkeypatch.setattr(watch, "settings", configured)
    with identity_scope(USER), TestClient(app) as client:
        yield client, calls, errors


def test_opt_in_quiet_hours_and_scope(api):
    client, calls, _ = api
    assert client.get(BASE).json() == {"subscriptions": []}
    quiet = dict(RULE, quiet_start="22:00", quiet_end="07:00")
    assert client.put(BASE + "/task", json=quiet).status_code == 200
    assert client.put(BASE + "/calendar", json=dict(quiet, muted=True)).status_code == 200
    assert client.get(BASE + "/inbox").json() == {"notifications": []}
    assert client.delete(BASE + "/task").status_code == 200
    assert calls == [
        ("watch_list", {}),
        ("watch_put", dict(quiet, source="task", muted=False)),
        ("watch_put", dict(quiet, source="calendar", muted=True)),
        ("watch_inbox", {}),
        ("watch_delete", {"source": "task"}),
    ]


@pytest.mark.parametrize(
    "bad",
    [
        {"confirmation": "yes"},
        {"timezone": "No/SuchZone"},
        {"muted": 1},
        {"quiet_start": "01:00"},
        {"quiet_end": "25:00", "quiet_start": "01:00"},
        {"quiet_start": "12:00", "quiet_end": "12:00"},
        {"tenant_id": str(uuid4())},
        {"owner_id": str(uuid4())},
        {"source": "task"},
        {"message": "send this"},
    ],
)
def test_invalid_settings_never_reach_toolbox(api, bad):
    client, calls, _ = api
    assert client.put(BASE + "/task", json=RULE | bad).status_code == 422
    assert client.put(BASE + "/email", json=RULE).status_code == 422
    assert not calls


def test_membership_and_failure_redaction(api):
    client, calls, errors = api
    with identity_scope(replace(USER, role="viewer")):
        assert client.get(BASE).status_code == 403
    assert not calls
    errors.extend([PermissionError("private"), watch.StorageUnavailable("private")])
    for status in (403, 503):
        response = client.get(BASE)
        assert response.status_code == status and "private" not in response.text


def test_inbox_distinguishes_activity_from_watched_record(api, monkeypatch):
    client, _, _ = api
    notice = {
        "event_id": 17, "entity_id": 39, "kind": "event_scheduled", "source": "calendar",
        "received_at": "2026-10-20T10:00:00Z", "delivered_at": "2026-10-20T11:00:00Z",
    }

    async def read(operation, payload):
        assert operation == "watch_inbox" and payload == {}
        return {"notifications": [notice]}

    monkeypatch.setattr(watch, "execute", read)
    response = client.get(BASE + "/inbox")
    assert response.json() == {"notifications": [{**notice, "activity_event_id": 17}]}
