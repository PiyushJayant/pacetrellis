"""Verify smoke_test checks survive python -O and never mask failures or partial cleanup."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from setup import smoke_test

REPO = Path(__file__).resolve().parents[1]
KEY = "k" * 32
TENANT = "11111111-1111-4111-8111-111111111111"
SUBJECT = "22222222-2222-4222-8222-222222222222"


def _argv():
    return [
        "smoke_test.py",
        "--project=test-project",
        "--region=us-central1",
        "--toolbox-url=https://toolbox.example.invalid",
        "--service-account=app@test-project.iam.gserviceaccount.com",
        "--dataset=reports",
        "--connection=db",
        "--timezone=Asia/Kolkata",
        "--auth-mode=disabled",
        "--identity-project=test-project",
        "--bootstrap-subject=unused",
        f"--tenant-id={TENANT}",
        f"--demo-subject-id={SUBJECT}",
    ]


def _setup_env(monkeypatch):
    for name, value in {
        "GOOGLE_CLOUD_PROJECT": "test-project",
        "PHASE5_ACTIVE": "true",
        "ENABLE_BILLABLE_PHASE": "true",
        "BILLING_ACK": "I_ACKNOWLEDGE_GCP_CHARGES",
        "PHASE5_APPROVED_PROJECT": "test-project",
        "PHASE5_APPROVED_ACTION": "verify",
        "PSEUDONYMIZATION_KEY": KEY,
    }.items():
        monkeypatch.setenv(name, value)


def test_require_and_decode_rows_fail_under_python_optimized():
    code = (
        "import sys; sys.path.insert(0, '.'); "
        "from setup import smoke_test; "
        "smoke_test._require(False, 'explicit check failed')"
    )
    proc = subprocess.run(
        [sys.executable, "-O", "-c", code],
        cwd=REPO, text=True, capture_output=True, timeout=15,
    )
    assert proc.returncode != 0
    assert "RuntimeError: explicit check failed" in proc.stderr

    decode_code = (
        "import sys; sys.path.insert(0, '.'); "
        "from setup import smoke_test; "
        "smoke_test.decode_rows('123')"
    )
    proc2 = subprocess.run(
        [sys.executable, "-O", "-c", decode_code],
        cwd=REPO, text=True, capture_output=True, timeout=15,
    )
    assert proc2.returncode != 0
    assert "RuntimeError: unexpected Toolbox response type: int" in proc2.stderr


BAD_RECEIPTS = [
    "[]", '[{"id":40}]', '[{"id":true}]', '[{"id":30.5}]', '[{"id":30},{"id":30}]',
    "[null]", "bogus", '{"rows":[{"id":30}],"result":[]}', '[{"id":9,"id":30}]',
    '[{"id":30,"error":"permission denied"}]',
]


@pytest.mark.parametrize("bad", BAD_RECEIPTS)
def test_readback_requires_one_exact_valid_match(bad):
    with pytest.raises((RuntimeError, ValueError)):
        smoke_test._verify_readback(smoke_test.decode_rows(bad), "list_events", 30)


def test_optimized_cleanup_rejects_invalid_receipts():
    code = """
import sys
from setup import smoke_test
for receipt in sys.argv[1:]:
    try:
        smoke_test._verify_deleted(receipt, 'delete_event', 30)
    except (RuntimeError, ValueError):
        continue
    raise SystemExit('invalid receipt accepted')
smoke_test._verify_deleted('[{"id":30}]', 'delete_event', 30)
"""
    subprocess.run(
        [sys.executable, "-O", "-c", code, *BAD_RECEIPTS],
        cwd=REPO, text=True, capture_output=True, timeout=15, check=True,
    )


@pytest.mark.parametrize("receipt", [*BAD_RECEIPTS, None, '[{"id":30}]'])
def test_smoke_main_requires_checked_cleanup(
    monkeypatch, capsys, approved_operation, receipt,
):
    _setup_env(monkeypatch)
    monkeypatch.setattr(sys, "argv", _argv())
    monkeypatch.setattr(smoke_test, "identity_token", lambda *a: "toolbox-token")

    def fake_tool(name, bound_params):
        if name == "create_task":
            return lambda **kw: json.dumps([
                {"id": 10, "title": kw["title"], "due_at_local": "2030-01-01 16:00",
                 "due_timezone": "Asia/Kolkata"}
            ])
        if name == "update_task_status":
            return lambda **_: json.dumps([{"id": 10, "status": "done"}])
        if name == "create_note":
            return lambda **kw: json.dumps([{"id": 20, "title": kw["title"]}])
        if name == "search_notes_semantic":
            return lambda **_: json.dumps([{"id": 20}])
        if name == "create_event":
            return lambda **kw: json.dumps([{"id": 30, "title": kw["title"]}])
        if name == "list_events":
            return lambda **_: json.dumps([{"id": 30}])
        if name == "delete_task":
            def delete_task(**_):
                calls = getattr(fake_tool, "deletes", 0) + 1
                fake_tool.deletes = calls
                return json.dumps([{"id": 10}] if calls == 1 else [])
            return delete_task
        if name == "delete_event":
            if receipt is not None:
                return lambda **_: receipt
            def fail_delete(**_):
                raise RuntimeError("cleanup exploded " + KEY)
            return fail_delete
        return lambda **_: json.dumps([{"id": 20}])

    client = MagicMock()
    client.load_tool.side_effect = fake_tool
    monkeypatch.setattr("toolbox_core.ToolboxSyncClient", lambda *a, **kw: client)
    bq = MagicMock()
    row = MagicMock(event_count=2)
    bq.query.return_value.result.return_value = [row]
    monkeypatch.setattr("google.cloud.bigquery.Client", lambda **_: bq)

    if receipt == '[{"id":30}]':
        smoke_test.main()
        assert "[OK]" in capsys.readouterr().out
        query = bq.query.call_args.args[0]
        assert "COUNT(DISTINCT event_type)" in query
        assert f"subject_id = '{SUBJECT}'::uuid" in query
    else:
        with pytest.raises(RuntimeError, match="cleanup failed.*delete_event:30:") as stop:
            smoke_test.main()
        out = capsys.readouterr().out
        assert "[OK]" not in out
        assert KEY not in out + str(stop.value)
    client.close.assert_called_once()
    assert client.load_tool.call_args.args == ("delete_note",)


@pytest.mark.parametrize("matches", [0, 1, 2])
def test_smoke_main_preserves_sanitized_primary_error_and_partial_writes(
    monkeypatch, capsys, approved_operation, matches,
):
    _setup_env(monkeypatch)
    monkeypatch.setattr(sys, "argv", _argv())
    monkeypatch.setattr(smoke_test, "identity_token", lambda *a: "secret-toolbox-jwt")

    created = []
    deleted = []

    def fake_tool(name, bound_params):
        if name == "create_task":
            return lambda **kw: json.dumps([
                {"id": 10, "title": kw["title"], "due_at_local": "2030-01-01 16:00",
                 "due_timezone": "Asia/Kolkata"}
            ])
        if name == "update_task_status":
            return lambda **_: json.dumps([{"id": 10, "status": "done"}])
        if name == "create_note":
            def fail_note(**kw):
                created.append(kw["title"])
                raise RuntimeError("note error secret-toolbox-jwt " + KEY)
            return fail_note
        if name == "list_notes":
            assert bound_params == {"tenant_id": TENANT, "subject_id": SUBJECT}
            return lambda tag: json.dumps([
                {"id": 99, "title": created[0] + " unrelated"},
                *({"id": 20 + i, "title": created[0]} for i in range(matches)),
            ])
        if name == "delete_note":
            def delete_note(note_id):
                deleted.append(note_id)
                return json.dumps([{"id": note_id}])
            return delete_note
        if name == "delete_task":
            def fail_cleanup(**_):
                raise OSError("delete failed")
            return fail_cleanup
        if name in {"search_notes_semantic", "create_event", "list_events"}:
            def unexpected(**_):
                raise AssertionError(f"unexpected tool call {name}")
            return unexpected
        raise AssertionError(f"unexpected tool {name}")

    client = MagicMock()
    client.load_tool.side_effect = fake_tool
    monkeypatch.setattr("toolbox_core.ToolboxSyncClient", lambda *a, **kw: client)

    with pytest.raises(RuntimeError) as stop:
        smoke_test.main()
    message = str(stop.value)
    assert "RuntimeError: note error [REDACTED] [REDACTED]" in message
    assert "delete_task:10:OSError" in message
    assert ("delete_note:unknown:RuntimeError" in message) == (matches != 1)
    assert deleted == ([20] if matches == 1 else [])
    assert "secret-toolbox-jwt" not in message and KEY not in message
    out = capsys.readouterr().out
    assert "[OK]" not in out


def test_chat_create_conflict_never_deletes_a_preexisting_session(monkeypatch):
    from urllib.error import HTTPError

    calls = []

    def request(url, *, method, **kwargs):
        calls.append(method)
        raise HTTPError(url, 409, "Conflict user-tok invoker-tok", {}, None)

    monkeypatch.setattr(smoke_test, "request_json", request)
    with pytest.raises(RuntimeError, match="Conflict") as stop:
        smoke_test.verify_chat_tool_completion(
            "https://assistant.example.invalid", None, user_id=SUBJECT, token="user-tok",
            invoker_token="invoker-tok",
        )
    assert calls == ["POST"]
    assert "user-tok" not in str(stop.value) and "invoker-tok" not in str(stop.value)
    assert stop.value.__cause__ is None


def test_chat_cleanup_attempted_even_when_create_response_is_lost(monkeypatch):
    calls = []

    def request(url, *, method, **kwargs):
        calls.append((url, method))
        if method == "POST":
            raise TimeoutError("lost user-tok")

    monkeypatch.setattr(smoke_test, "request_json", request)
    with pytest.raises(RuntimeError, match=r"TimeoutError: lost \[REDACTED\]"):
        smoke_test.verify_chat_tool_completion(
            "https://assistant.example.invalid", None, user_id=SUBJECT, token="user-tok",
        )
    assert calls == [(calls[0][0], "POST"), (calls[0][0], "DELETE")]


def _chat_events():
    tool = {"name": "search_notes_semantic", "id": "call_1"}
    result = json.dumps([{"id": 42, "title": "smoke-abc launch note"}])
    return [
        {"content": {"role": "model", "parts": [{"functionCall": tool.copy()}]}},
        {"content": {"role": "user", "parts": [{"functionResponse": {
            **tool, "response": {"result": result},
        }}]}},
        {"content": {"role": "model", "parts": [{"text": "### Notes\nsmoke-abc"}]}},
    ]


@pytest.mark.parametrize("fault", [
    "mixed", "missing", "reversed", "wrong_id", "failed", "wrong_note", "partial", "thought",
    "error", "truncated", "wrong_role", "intermediate",
])
def test_chat_smoke_requires_tool_result_and_final_visible_answer(monkeypatch, fault):
    events = _chat_events()
    call, result, answer = events
    response = result["content"]["parts"][0]["functionResponse"]
    if fault == "mixed":
        answer["content"]["parts"].append({"functionCall": {"name": "private"}})
    elif fault == "missing":
        events.remove(result)
    elif fault == "reversed":
        events[:2] = [result, call]
    elif fault == "wrong_id":
        response["id"] = "another_call"
    elif fault == "failed":
        response["response"] = {"error": "private failure"}
    elif fault == "wrong_note":
        response["response"]["result"] = "[]"
    elif fault == "partial":
        answer["partial"] = True
    elif fault == "thought":
        answer["content"]["parts"][0]["thought"] = True
    elif fault == "error":
        answer["error_message"] = "private failure"
    elif fault == "truncated":
        answer["finishReason"] = "MAX_TOKENS"
    elif fault == "wrong_role":
        answer["content"]["role"] = "user"
    elif fault == "intermediate":
        events.append({"content": {"role": "model", "parts": [{"text": "### Notes\nOther"}]}})
    methods = []

    def request(url, *, method, **kwargs):
        methods.append(method)
        return events if url.endswith("/run") else {}

    monkeypatch.setattr(smoke_test, "request_json", request)
    with pytest.raises(RuntimeError, match="Chat smoke failed") as stop:
        smoke_test.verify_chat_tool_completion(
            "https://assistant.example.invalid", "smoke-abc", user_id=SUBJECT, token="user-tok",
        )
    assert "private" not in str(stop.value)
    assert methods == ["POST", "POST", "DELETE"]


def test_chat_smoke_forwards_invoker_token_and_reports_cleanup_error(monkeypatch):
    seen = []

    def request(url, *, method="GET", payload=None, token="", invoker_token=""):
        seen.append((method, url, invoker_token))
        if method == "POST" and url.endswith("/run"):
            return _chat_events()
        if method == "DELETE":
            raise RuntimeError("delete failed " + invoker_token)
        return {}

    monkeypatch.setattr(smoke_test, "request_json", request)
    with pytest.raises(RuntimeError, match="session cleanup failed \\(RuntimeError\\)"):
        smoke_test.verify_chat_tool_completion(
            "https://assistant.example.invalid",
            "smoke-abc",
            user_id=SUBJECT,
            token="user-tok",
            invoker_token="invoker-tok",
        )
    assert all(inv == "invoker-tok" for _, _, inv in seen)
    assert [m for m, _, _ in seen] == ["POST", "POST", "DELETE"]


def test_chat_smoke_keeps_primary_error_when_session_cleanup_also_fails(monkeypatch):
    def request(url, *, method="GET", payload=None, token="", invoker_token=""):
        if method == "POST" and url.endswith("/run"):
            raise ValueError("primary failure user-tok")
        if method == "DELETE":
            raise OSError("cleanup boom")
        return {}

    monkeypatch.setattr(smoke_test, "request_json", request)
    with pytest.raises(RuntimeError) as stop:
        smoke_test.verify_chat_tool_completion(
            "https://assistant.example.invalid",
            "smoke-abc",
            user_id=SUBJECT,
            token="user-tok",
            invoker_token="invoker-tok",
        )
    assert "ValueError: primary failure [REDACTED]" in str(stop.value)
    assert "session cleanup failed (OSError)" in str(stop.value)
    assert "user-tok" not in str(stop.value)
    assert stop.value.__cause__ is None


def test_chat_smoke_sanitizes_primary_error_even_when_cleanup_succeeds(monkeypatch):
    def request(url, *, method="GET", payload=None, token="", invoker_token=""):
        if method == "POST" and url.endswith("/run"):
            raise ValueError(f"primary failure {token} {invoker_token}")
        return {}

    monkeypatch.setattr(smoke_test, "request_json", request)
    with pytest.raises(RuntimeError) as stop:
        smoke_test.verify_chat_tool_completion(
            "https://assistant.example.invalid",
            "smoke-abc",
            user_id=SUBJECT,
            token="user-tok",
            invoker_token="invoker-tok",
        )
    assert "ValueError: primary failure [REDACTED] [REDACTED]" in str(stop.value)
    assert "user-tok" not in str(stop.value) and "invoker-tok" not in str(stop.value)
    assert stop.value.__cause__ is None


@pytest.mark.parametrize("fault", ["missing", "same", "region", "assistant", "toolbox", "ok"])
def test_private_invocation_scope_checked_before_transport(monkeypatch, fault):
    import argparse

    _setup_env(monkeypatch)
    for key, value in {
        "ENVIRONMENT": "staging", "APP_MODE": "full", "AUTH_MODE": "identity_platform",
        "ASSISTANT_SA_NAME": "app", "ASSISTANT_SERVICE_NAME": "assistant",
        "TOOLBOX_SERVICE_NAME": "toolbox", "BIGQUERY_DATASET": "reports",
        "BIGQUERY_CONNECTION_ID": "db", "DEFAULT_TENANT_ID": TENANT, "DEMO_SUBJECT_ID": SUBJECT,
        "BOOTSTRAP_IDP_SUBJECT": "synthetic", "SMOKE_ID_TOKEN": "user",
        "ASSISTANT_INVOKER_TOKEN": {"missing": "", "same": "user"}.get(fault, "invoker"),
    }.items():
        monkeypatch.setenv(key, value)
    app = "https://candidate---app.run.app"
    toolbox = "https://toolbox.run.app"
    read = MagicMock(side_effect=[
        json.dumps({"status": {"traffic": [{"tag": "candidate", "url": app}]}}), toolbox,
    ])
    monkeypatch.setattr(smoke_test, "_command", read)
    args = argparse.Namespace(
        auth_mode="identity_platform", analytics_only=False, project="test-project",
        region="other" if fault == "region" else "us-central1", dataset="reports",
        connection="db", timezone="Asia/Kolkata", tenant_id=TENANT, demo_subject_id=SUBJECT,
        bootstrap_subject="synthetic", service_account="app@test-project.iam.gserviceaccount.com",
        assistant_url="https://other.run.app" if fault == "assistant" else app,
        toolbox_url="https://other.run.app" if fault == "toolbox" else toolbox,
    )
    if fault == "ok":
        smoke_test._check_private_targets(args)
    else:
        with pytest.raises(RuntimeError, match="Private smoke"):
            smoke_test._check_private_targets(args)
    if fault in {"missing", "same", "region"}:
        read.assert_not_called()
