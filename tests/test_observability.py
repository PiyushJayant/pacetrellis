from __future__ import annotations

import json
import logging
from dataclasses import replace

from fastapi import FastAPI
from fastapi.testclient import TestClient

import main
from productivity_intelligence import identity
from productivity_intelligence.observability import (
    JsonLogFormatter,
    request_observability_middleware,
)


def test_request_middleware_preserves_or_creates_correlation_id():
    response = TestClient(main.app).get("/healthz", headers={"X-Request-ID": "test-request"})
    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "test-request"


def test_structured_formatter_excludes_credentials_and_body():
    record = logging.LogRecord(
        "test",
        logging.INFO,
        __file__,
        1,
        "request completed",
        (),
        None,
    )
    record.method = "POST"
    record.path = "/run"
    record.status = 200
    record.latency_ms = 12.5
    payload = json.loads(JsonLogFormatter().format(record))
    assert payload["path"] == "/run"
    assert "body" not in payload
    assert "headers" not in payload


def test_denial_is_correlated_without_recording_untrusted_paths(monkeypatch, caplog):
    monkeypatch.setattr(
        identity, "settings", replace(identity.settings, auth_mode="identity_platform")
    )
    caplog.set_level(logging.INFO, logger="productivity.request")
    response = TestClient(main.app).get("/apps/private-name", headers={"X-Request-ID": "a b"})
    assert response.status_code == 401
    assert len(response.headers["X-Request-ID"]) == 32
    records = [r for r in caplog.records if r.name == "productivity.request"]
    assert records[-1].path == "unmatched"
    assert records[-1].status == 401


def test_log_route_template_excludes_private_ids(caplog):
    app = FastAPI()
    app.middleware("http")(request_observability_middleware)

    @app.get("/goals/{goal_id}")
    def get_goal(goal_id: str):
        return {"ok": True}

    caplog.set_level(logging.INFO, logger="productivity.request")
    assert TestClient(app).get("/goals/private-id").status_code == 200
    records = [r for r in caplog.records if r.name == "productivity.request"]
    assert records[-1].path == "/goals/{goal_id}"
