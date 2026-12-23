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


def test_smoke_main_fails_on_cleanup_error_and_omits_ok(monkeypatch, capsys):
    _setup_env(monkeypatch)
    monkeypatch.setattr(sys, "argv", _argv())
    monkeypatch.setattr(smoke_test, "identity_token", lambda *a: "toolbox-token")

    def fake_tool(name, bound_params):
        if name == "create_task":
            return lambda **_: json.dumps([
                {"id": 10, "due_at_local": "2030-01-01 16:00", "due_timezone": "Asia/Kolkata"}
            ])
        if name == "update_task_status":
            return lambda **_: json.dumps([{"id": 10, "status": "done"}])
        if name == "create_note":
            return lambda **_: json.dumps([{"id": 20}])
        if name == "search_notes_semantic":
            return lambda **_: json.dumps([{"id": 20}])
        if name == "create_event":
            return lambda **_: json.dumps([{"id": 30}])
        if name == "list_events":
            return lambda **_: json.dumps([{"id": 30}])
        if name == "delete_task":
            calls = getattr(fake_tool, "deletes", 0) + 1
            fake_tool.deletes = calls
            return lambda **_: json.dumps([{"id": 10}] if calls == 1 else [])
        if name == "delete_event":
            def fail_delete(**_):
                raise RuntimeError("cleanup exploded " + KEY)
            return fail_delete
        return lambda **_: json.dumps([{"id": 20}])

    client = MagicMock()
    client.load_tool.side_effect = fake_tool
    monkeypatch.setattr(smoke_test, "ToolboxSyncClient", lambda *a, **kw: client)
    bq = MagicMock()
    row = MagicMock(event_count=2)
    bq.query.return_value.result.return_value = [row]
    monkeypatch.setattr(smoke_test.bigquery, "Client", lambda **_: bq)

    with pytest.raises(RuntimeError, match="cleanup failed.*delete_event:30:RuntimeError"):
        smoke_test.main()
    out = capsys.readouterr().out
    assert "[OK]" not in out
    assert KEY not in out


def test_smoke_main_preserves_sanitized_primary_error_and_partial_writes(monkeypatch, capsys):
    _setup_env(monkeypatch)
    monkeypatch.setattr(sys, "argv", _argv())
    monkeypatch.setattr(smoke_test, "identity_token", lambda *a: "secret-toolbox-jwt")

    def fake_tool(name, bound_params):
        if name == "create_task":
            return lambda **_: json.dumps([
                {"id": 10, "due_at_local": "2030-01-01 16:00", "due_timezone": "Asia/Kolkata"}
            ])
        if name == "update_task_status":
            return lambda **_: json.dumps([{"id": 10, "status": "done"}])
        if name == "create_note":
            def fail_note(**_):
                raise RuntimeError("note error secret-toolbox-jwt " + KEY)
            return fail_note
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
    monkeypatch.setattr(smoke_test, "ToolboxSyncClient", lambda *a, **kw: client)

    with pytest.raises(RuntimeError) as stop:
        smoke_test.main()
    message = str(stop.value)
    assert "RuntimeError: note error [REDACTED] [REDACTED]" in message
    assert "delete_task:10:OSError" in message
    assert "secret-toolbox-jwt" not in message and KEY not in message
    out = capsys.readouterr().out
    assert "[OK]" not in out


def test_chat_smoke_forwards_invoker_token_and_reports_cleanup_error(monkeypatch):
    seen = []

    def request(url, *, method="GET", payload=None, token="", invoker_token=""):
        seen.append((method, url, invoker_token))
        if method == "POST" and url.endswith("/run"):
            return [{"content": {"parts": [
                {"functionCall": {"name": "search_notes_semantic"}},
                {"text": "### Notes\nsmoke-abc"},
            ]}}]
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
