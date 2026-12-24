"""Private dispatch checks with stubbed OIDC, Toolbox and Cloud Tasks transports."""

import base64
import json
import re
import time
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from google.auth.exceptions import TransportError

from productivity_intelligence import dispatch

URL = "https://private.example.run.app"
TOOLBOX = "https://toolbox.example.run.app"
SCANNER = "scanner@test-project.iam.gserviceaccount.com"
WORKER = "task-worker@test-project.iam.gserviceaccount.com"
SCAN = "/internal/scan"
WORK = "/internal/work"
JOB = {"job_id": str(uuid4())}
SCHEDULER = {"Authorization": "Bearer scan"}
QUEUE = {"Authorization": "Bearer work"}


@pytest.fixture
def harness(monkeypatch):
    for key, value in {
        "ENVIRONMENT": "production",
        "ENABLE_WORKFLOW_DISPATCH": "true",
        "DISPATCH_URL": URL,
        "DISPATCH_QUEUE": "workflow",
        "DISPATCH_SCHEDULER_SA": SCANNER,
        "DISPATCH_TASKS_SA": WORKER,
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(
        dispatch,
        "settings",
        replace(
            dispatch.settings,
            auth_mode="identity_platform",
            app_mode="full",
            google_cloud_project="test-project",
            region="us-central1",
            toolbox_url=TOOLBOX,
            toolbox_audience=TOOLBOX,
        ),
    )
    out = SimpleNamespace(
        client=TestClient(dispatch.app), commands=[], claims={}, reply={"jobs": []}
    )

    def verify(token, request, audience):
        assert audience == URL
        if token == "invalid":
            raise ValueError("secret")
        if token == "offline":
            raise TransportError("secret")
        return dict(
            {
                "aud": audience,
                "iss": "https://accounts.google.com",
                "email": SCANNER if token == "scan" else WORKER,
                "email_verified": True,
                "exp": int(time.time()) + 60,
            },
            **out.claims,
        )

    def tool(name):
        assert name == "dispatch_command"

        def command(operation, payload):
            out.commands.append((operation, json.loads(payload)))
            if isinstance(out.reply, Exception):
                raise out.reply
            return json.dumps([{"result": json.dumps(out.reply)}])

        return command

    session = MagicMock()
    out.post = session.__enter__.return_value.post
    out.post.return_value.status_code = 200
    monkeypatch.setattr(dispatch.id_token, "verify_oauth2_token", verify)
    monkeypatch.setattr(dispatch.runtime_store, "_tool", tool)
    monkeypatch.setattr(dispatch.google.auth, "default", lambda **_: ("adc", None))
    monkeypatch.setattr(dispatch, "AuthorizedSession", lambda _: session)
    return out


@pytest.mark.parametrize(
    "variable,value",
    [
        ("ENVIRONMENT", "development"),
        ("ENABLE_WORKFLOW_DISPATCH", "TRUE"),
        ("ENABLE_WORKFLOW_DISPATCH", "0"),
        ("DISPATCH_TASKS_SA", SCANNER),
        ("DISPATCH_SCHEDULER_SA", "bad@example.com"),
        ("DISPATCH_URL", "http://insecure"),
        ("DISPATCH_URL", URL + "/path"),
        ("DISPATCH_URL", "https://..run.app"),
        ("DISPATCH_URL", "https://-bad.run.app"),
        ("DISPATCH_URL", TOOLBOX),
        ("DISPATCH_QUEUE", "../bad"), ("DISPATCH_QUEUE", "_jobs"),
        ("DISPATCH_QUEUE", "-jobs"), ("DISPATCH_QUEUE", "a" * 101),
    ],
)
def test_invalid_configuration_never_dispatches(harness, monkeypatch, variable, value):
    monkeypatch.setenv(variable, value)
    assert harness.client.post(SCAN, headers=SCHEDULER).status_code == 500
    assert not harness.commands


def test_disabled_and_demo_fail_closed(harness, monkeypatch):
    monkeypatch.delenv("ENABLE_WORKFLOW_DISPATCH")
    assert harness.client.post(SCAN, headers=SCHEDULER).status_code == 404
    assert harness.client.post(WORK, headers=QUEUE, json=JOB).status_code == 404
    monkeypatch.setenv("ENABLE_WORKFLOW_DISPATCH", "true")
    monkeypatch.setattr(dispatch, "settings", replace(dispatch.settings, auth_mode="disabled"))
    assert harness.client.post(SCAN, headers=SCHEDULER).status_code == 500
    assert harness.client.get("/docs").status_code == 404
    assert not harness.commands


@pytest.mark.parametrize(
    "claims",
    [
        {"email_verified": False},
        {"email_verified": "true"},
        {"aud": TOOLBOX},
        {"exp": 1},
        {"iss": "untrusted"},
        {"email": "admin@example.com"},
    ],
)
@pytest.mark.parametrize("endpoint,headers,body", [(SCAN, SCHEDULER, None), (WORK, QUEUE, JOB)])
def test_oidc_claims_are_strict(harness, claims, endpoint, headers, body):
    harness.claims = claims
    assert harness.client.post(endpoint, headers=headers, json=body).status_code == 403
    assert not harness.commands


def test_principals_are_distinct_and_token_errors_are_redacted(harness):
    client = harness.client
    assert client.post(SCAN).status_code == 401
    assert client.post(WORK, json=JOB).status_code == 401
    assert client.post(SCAN, headers=QUEUE).status_code == 403
    assert client.post(WORK, headers=SCHEDULER, json=JOB).status_code == 403
    for token, code in [("invalid", 401), ("offline", 503)]:
        response = client.post(SCAN, headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == code
        assert "secret" not in response.text
    assert not harness.commands


def test_scan_only_enqueues_opaque_ids_and_reuses_names_after_lost_response(harness):
    harness.reply = {"jobs": [JOB]}
    harness.post.side_effect = TimeoutError("uncertain")
    assert harness.client.post(SCAN, headers=SCHEDULER).status_code == 503
    harness.post.side_effect = None
    harness.post.return_value.status_code = 409
    harness.post.return_value.json.return_value = {"error": {"status": "ALREADY_EXISTS"}}
    result = harness.client.post(SCAN, headers=SCHEDULER)
    assert result.json() == {"enqueued": 0, "duplicates": 1}
    first, second = harness.post.call_args_list
    # Each scan can have a different trace. The job, routing, OIDC and all
    # other request parameters must be identical across enqueue retries.
    def comparable(call):
        params = deepcopy(call.kwargs)
        headers = params["json"]["task"]["httpRequest"]["headers"]
        if "traceparent" in headers:
            assert re.fullmatch(r"00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}", headers["traceparent"])
            del headers["traceparent"]
        assert headers == {"Content-Type": "application/json"}
        return call.args, params

    assert comparable(first) == comparable(second)
    resource = "projects/test-project/locations/us-central1/queues/workflow/tasks"
    assert first.args == (f"https://cloudtasks.googleapis.com/v2/{resource}",)
    assert first.kwargs["timeout"] == 5 and not first.kwargs["allow_redirects"]
    task = first.kwargs["json"]["task"]
    assert task["name"] == resource + "/" + JOB["job_id"]
    http = task["httpRequest"]
    assert http["oidcToken"] == {"serviceAccountEmail": WORKER, "audience": URL}
    assert http["url"] == URL + WORK
    assert json.loads(base64.b64decode(http["body"])) == JOB
    assert harness.commands == [("scan", {"limit": 10})] * 2
    harness.post.return_value.json.return_value = {"error": {"status": "ABORTED"}}
    assert harness.client.post(SCAN, headers=SCHEDULER).status_code == 503


def test_scan_rejects_oversized_or_untrusted_batches(harness):
    for jobs in ([dict(JOB, owner_id="secret")], [JOB] * 21, [{"job_id": "secret"}], [JOB, JOB]):
        harness.reply = {"jobs": jobs}
        response = harness.client.post(SCAN, headers=SCHEDULER, json={"limit": 20})
        assert response.status_code == 503 and "secret" not in response.text
    harness.post.assert_not_called()
    harness.reply = {"jobs": [JOB]}
    assert harness.client.post(SCAN, headers=SCHEDULER).json() == {"enqueued": 1, "duplicates": 0}


def test_client_cannot_supply_scope_or_overrides(harness):
    for data in ({"limit": 0}, {"limit": 21}, {"limit": True}, {"tenant_id": "secret"}):
        assert harness.client.post(SCAN, headers=SCHEDULER, json=data).status_code == 422
    response = harness.client.post(WORK, headers=QUEUE, json=dict(JOB, subject_id="secret"))
    assert response.status_code == 422 and "secret" not in response.text
    assert not harness.commands


@pytest.mark.parametrize("status", ["completed", "duplicate", "stale", "failed", "denied"])
def test_terminal_work_is_acknowledged_without_leaking_data(harness, status):
    harness.reply = {"status": status, "message": "secret"}
    response = harness.client.post(WORK, headers=QUEUE, json=JOB)
    assert response.status_code == 200 and response.json() == {"status": status}
    assert harness.commands == [("work", JOB)]
    harness.post.assert_not_called()


@pytest.mark.parametrize("reply", [{"status": "retry"}, {}, RuntimeError("secret")])
def test_transient_failures_request_redelivery(harness, reply, caplog):
    harness.reply = reply
    response = harness.client.post(WORK, headers=QUEUE, json=JOB)
    assert response.status_code == 503 and response.headers["Retry-After"] == "5"
    assert "secret" not in response.text + caplog.text


def test_dispatch_records_are_bounded_and_private(harness, caplog):
    caplog.set_level("INFO", logger=dispatch.__name__)
    harness.reply = {"jobs": [JOB]}
    assert harness.client.post(SCAN, headers=SCHEDULER).status_code == 200
    harness.reply = {"status": "failed", "secret": JOB}
    assert harness.client.post(WORK, headers=QUEUE, json=JOB).status_code == 200
    scan, work = [r for r in caplog.records if r.name == dispatch.__name__]
    assert scan.dispatch_enqueued == 1 and scan.dispatch_duplicates == 0
    assert scan.workflow_operation == "scan" and scan.dispatch_status == "completed"
    assert work.workflow_operation == "work.failed" and work.dispatch_status == "failed"
    assert scan.latency_ms >= 0 and work.latency_ms >= 0
    assert JOB["job_id"] not in str([vars(scan), vars(work)])


def test_idle_scheduler_never_calls_a_model_or_enqueues(harness, monkeypatch):
    from google.adk.models.google_llm import Gemini

    model = MagicMock(side_effect=AssertionError("idle model invocation"))
    monkeypatch.setattr(Gemini, "generate_content_async", model)
    response = harness.client.post(SCAN, headers=SCHEDULER)
    assert response.status_code == 200 and response.json() == {"enqueued": 0, "duplicates": 0}
    assert [op for op, _ in harness.commands] == ["scan"]
    harness.post.assert_not_called()
    model.assert_not_called()
