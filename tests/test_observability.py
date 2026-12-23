from __future__ import annotations

import json
import logging
from dataclasses import replace
from io import StringIO

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import main
from productivity_intelligence import identity, observability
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


@pytest.mark.parametrize("structured", [True, False])
def test_formatter_removes_third_party_messages_args_and_tracebacks(monkeypatch, structured):
    stream = StringIO()
    root, access = logging.getLogger(), logging.getLogger("uvicorn.access")
    monkeypatch.setattr(root, "handlers", [logging.StreamHandler(stream)])
    monkeypatch.setattr(root, "level", root.level)
    monkeypatch.setattr(access, "handlers", [logging.StreamHandler(stream)])
    monkeypatch.setattr(access, "propagate", False)
    sdk = logging.getLogger("google.adk.private-agent")
    monkeypatch.setattr(sdk, "handlers", [])
    monkeypatch.setattr(sdk, "propagate", False)
    monkeypatch.setattr(logging, "lastResort", logging.StreamHandler(stream))
    monkeypatch.setattr(observability, "settings", replace(
        observability.settings, structured_logging=structured,
    ))
    observability.configure_logging()
    access.warning('%s "%s %s HTTP/%s" %d', "127.0.0.1", "POST",
                   "/users/private-user?key=private-key", "1.1", 409)
    try:
        raise ValueError("private-provider-response")
    except ValueError:
        sdk.exception(
            "Authorization: Bearer %s", "private-token", stack_info=True,
        )
    logging.getLogger("productivity.model").warning(
        "tool budget exhausted", extra={
            "budget_limit": "repeated_read", "tool_calls": 2,
            "agent": "private-user", "dispatch_status": "private-credential",
            "estimated_cost_usd": float("nan"), "path": "/users/private-name",
            "output_tokens": {"key": "private-value"}, "latency_ms": "private-status",
        },
    )
    output = stream.getvalue()
    assert "private-" not in output and "NaN" not in output and "Traceback" not in output
    assert "tool budget exhausted" in output and "repeated_read" in output
    assert len(output.splitlines()) == 3
    if structured:
        assert json.loads(output.splitlines()[-1])["tool_calls"] == 2


def test_logger_never_formats_untrusted_arguments_or_literal_text():
    class Untrusted:
        def __str__(self):
            pytest.fail("unsafe interpolation")

    for msg, args in [
        ("Cannot load Toolbox toolset %s (%s)", (Untrusted(), Untrusted())),
        ("private-uid Bearer private-token", ()),
    ]:
        record = logging.LogRecord("productivity_intelligence.tools", 30, "", 0, msg, args, None)
        output = JsonLogFormatter().format(record)
        assert "private-" not in output


def test_caller_correlation_value_cannot_inject_log_content(monkeypatch):
    output = StringIO()
    logger = logging.getLogger("productivity.request")
    handler = logging.StreamHandler(output)
    handler.setFormatter(JsonLogFormatter())
    monkeypatch.setattr(logger, "handlers", [handler])
    app = FastAPI()
    app.middleware("http")(request_observability_middleware)

    @app.get("/private/{record_id}")
    def sample(record_id: str):
        return {"ok": True}

    client = TestClient(app)
    caller = "sensitive.session.credential"
    response = client.get("/private/user-id", headers={"X-Request-ID": caller})
    assert response.status_code == 200
    record = json.loads(output.getvalue())
    assert record["path"] == "/private/{record_id}"
    assert record["request_id"] and caller not in output.getvalue()


def test_phase9_path_redaction_across_runtime_paths():
    formatter = JsonLogFormatter()
    cases = [
        ("productivity.request", logging.INFO, "request completed",
         {"method": "POST", "path": "/run", "status": 200, "latency_ms": 14.2}, None),
        ("productivity.model", logging.WARNING, "model budget exhausted",
         {"budget_limit": "tokens", "model_calls": 3, "model_tokens": 5000},
         TimeoutError("secret")),
        ("productivity_intelligence.tools", logging.WARNING,
         "Cannot load Toolbox toolset %s (%s)", {"status": 503},
         ConnectionError("https://secret")),
        ("productivity_intelligence.analytics_tools", logging.WARNING,
         "Bounded productivity analytics query failed", {"status": 500},
         TimeoutError("sql-secret")),
        ("productivity_intelligence.dispatch", logging.INFO, "Dispatch result",
         {"workflow_operation": "work.failed", "dispatch_status": "failed", "latency_ms": 88.0},
         ValueError("job-payload-secret")),
        ("setup.privacy_job", logging.ERROR, "erasure failed for %s", {},
         RuntimeError("subject-secret")),
    ]
    for name, level, msg, extra, exc in cases:
        exc_info = (type(exc), exc, None) if exc is not None else None
        args = ("private-arg", "secret-token") if "%s" in msg else ()
        record = logging.LogRecord(name, level, __file__, 1, msg, args, exc_info)
        record.__dict__.update(extra)
        record.__dict__.update({
            "url": "https://example.invalid?token=secret",
            "tenant_id": "secret-tenant",
            "subject_id": "secret-subject",
            "payload": "secret-payload",
        })
        rendered = formatter.format(record)
        data = json.loads(rendered)
        for leak in ("secret", "private-arg", "example.invalid", "tenant_id", "subject_id",
                     "payload"):
            assert leak not in rendered
        if name == "setup.privacy_job":
            assert data["logger"] == "dependency"
            assert data["message"] == "diagnostic details withheld"
        if isinstance(exc, TimeoutError):
            assert data["exception_type"] == "TimeoutError"
