"""Synthetic candidate responses only. Never invoke network, gcloud or Git."""

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from setup import runtime_probe as probe

SHA = "a" * 40
DIGEST = "sha256:" + "b" * 64
HOST = "candidate---assistant.example.run.app"
TOKEN = "synthetic.token.only"
PAYLOADS = {
    probe.PATHS[0]: {"goals": [], "updated_at": "2026-12-20T00:00:00Z"},
    probe.PATHS[1]: {"approvals": []},
    probe.PATHS[2]: {"subscriptions": [{"source": "task", "muted": True, "timezone": "UTC"}]},
}


@pytest.fixture
def fake(monkeypatch, tmp_path):
    for name, value in {
        **probe.GATES,
        "SMOKE_ID_TOKEN": TOKEN,
        "GOOGLE_CLOUD_PROJECT": "test-project",
        "REGION": "us-central1",
        "AR_REPO": "test-repo",
        "ASSISTANT_SERVICE_NAME": "assistant",
        "MONITORING_P95_LATENCY_MS": "2000",
    }.items():
        monkeypatch.setenv(name, value)
    image = "us-central1-docker.pkg.dev/test-project/test-repo/assistant"
    (tmp_path / "release-manifest.txt").write_text(f"{SHA}\n{image}@{DIGEST}\ntoolbox\nmigrate\n")
    monkeypatch.setattr(probe, "ROOT", tmp_path)
    monkeypatch.setattr(probe, "discover_migrations", lambda _: [])
    candidate = {"revisionName": "assistant-001", "url": f"https://{HOST}", "tag": "candidate"}

    def command(args, **kwargs):
        assert "SMOKE_ID_TOKEN" not in kwargs["env"] and TOKEN not in str(args)
        if args[0] == "git":
            return MagicMock(stdout=SHA)
        assert "--project=test-project" in args
        if "services" in args:
            return MagicMock(stdout=json.dumps({"status": {"traffic": [candidate]}}))
        return MagicMock(stdout=DIGEST)

    monkeypatch.setattr(probe.subprocess, "run", command)
    http = MagicMock()
    monkeypatch.setattr(probe, "HTTPSConnection", http)
    conn = http.return_value
    response = conn.getresponse.return_value
    response.status = 200
    response.headers.get_content_type.return_value = "application/json"
    response.read.side_effect = [json.dumps(d).encode() for d in PAYLOADS.values()]
    return candidate, http


def test_plan_has_no_cloud_or_credential_dependency(monkeypatch, capsys):
    monkeypatch.setattr(probe, "_command", lambda *_: pytest.fail("external command"))
    monkeypatch.setattr(sys, "argv", ["runtime_probe"])
    probe.main()
    result = json.loads(capsys.readouterr().out)
    assert result["mode"] == "plan" and not result["cloud_accessed"] and not result["passed"]
    assert result["checks"] == [] and len(result["migration_manifest_sha256"]) == 64


def test_probe_pins_target_and_emits_only_sanitized_measurements(fake):
    _, http = fake
    result = probe.probe(True)
    assert result["passed"] and result["failure"] is None
    assert result["release_sha"] == SHA and result["candidate_revision"] == "assistant-001"
    assert TOKEN not in str(result) and HOST not in str(result) and "UTC" not in str(result)
    assert [check["path"] for check in result["checks"]] == list(probe.PATHS)
    assert http.call_count == http.return_value.close.call_count == 3
    http.assert_called_with(HOST, timeout=5)
    for call, path in zip(http.return_value.request.call_args_list, probe.PATHS, strict=True):
        assert call.args == ("GET", path)
        assert call.kwargs["headers"]["Authorization"] == "Bearer " + TOKEN


@pytest.mark.parametrize("gate", [*probe.GATES, "SMOKE_ID_TOKEN", "MONITORING_P95_LATENCY_MS"])
def test_missing_gate_rejects_before_network(fake, monkeypatch, gate):
    monkeypatch.delenv(gate)
    result = probe.probe(True)
    assert result["failure"] == "gate" and not result["cloud_accessed"]
    fake[1].assert_not_called()


@pytest.mark.parametrize(
    "bad",
    [
        "https://evil.com",
        "https://candidate---app.run.app/path",
        "https://candidate---app.run.app@evil.com",
    ],
)
def test_untrusted_target_is_never_contacted(fake, bad):
    fake[0]["url"] = bad
    assert probe.probe(True)["failure"] == "candidate"
    fake[1].assert_not_called()


@pytest.mark.parametrize("key", [SHA, DIGEST])
def test_different_release_or_registry_digest_blocks_token_forwarding(fake, tmp_path, key):
    manifest = tmp_path / "release-manifest.txt"
    manifest.write_text(manifest.read_text().replace(key, key[:-1] + "c"))
    assert probe.probe(True)["failure"] == "candidate"
    fake[1].assert_not_called()


def test_stale_revision_digest_blocks_probe(fake, monkeypatch):
    original = probe._command

    def changed(*args):
        return DIGEST[:-1] + "c" if "revisions" in args else original(*args)

    monkeypatch.setattr(probe, "_command", changed)
    assert probe.probe(True)["failure"] == "candidate"
    fake[1].assert_not_called()


def test_oversized_body_fails_without_storing_user_content(fake):
    read = fake[1].return_value.getresponse.return_value.read
    read.side_effect = [b"x" * (probe.LIMIT + 1)]
    result = probe.probe(True)
    assert result["failure"] == "response"
    read.assert_called_once_with(probe.LIMIT + 1)
    assert len(json.dumps(result)) < 2048


def test_redirect_is_rejected_and_evidence_has_no_sensitive_details(fake, monkeypatch, tmp_path):
    fake[1].return_value.getresponse.return_value.status = 302
    path = tmp_path / "probe.json"
    monkeypatch.setattr(sys, "argv", ["probe", "--execute", "--evidence", str(path)])
    with pytest.raises(SystemExit) as stop:
        probe.main()
    assert stop.value.code == 1
    assert json.loads(path.read_text())["failure"] == "response"
    assert fake[1].call_count == 1
    assert TOKEN not in path.read_text()


def test_rejects_tag_change_between_requests(fake):
    def change(*args):
        fake[0]["revisionName"] = "assistant-002"

    fake[1].return_value.close.side_effect = change
    assert probe.probe(True)["failure"] == "candidate_changed"


def test_rejects_latency_violation(fake, monkeypatch):
    monkeypatch.setattr(probe.time, "monotonic", iter([0, 3]).__next__)
    result = probe.probe(True)
    assert result["failure"] == "latency" and result["checks"][0]["latency_ms"] == 3000


def test_rejects_body_and_sanitizes_transport_exception(fake):
    read = fake[1].return_value.getresponse.return_value.read
    read.side_effect = [b'{"tenant_id":"sensitive"}', TimeoutError("sensitive")]
    for reason in ("response", "transport"):
        result = probe.probe(True)
        assert result["failure"] == reason and "sensitive" not in str(result)


def test_phase5_probe_follows_explicit_billing_check():
    source = Path("setup/phase5.sh").read_text()
    command = source.split("\n  runtime-probe)\n")[1].split(";;")[0]
    assert command.index("require_phase5_acknowledgement") < command.index("--execute")
    assert "export -n SMOKE_ID_TOKEN" in command
    assert "$SMOKE_ID_TOKEN" not in source


def test_abbreviated_execute_cannot_start_probe(fake, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["runtime_probe", "--ex"])
    with pytest.raises(SystemExit) as stop:
        probe.main()
    assert stop.value.code == 2
    fake[1].assert_not_called()


def test_cloud_sdk_launcher_is_resolved_before_execution(monkeypatch):
    run = MagicMock(return_value=MagicMock(stdout="ok"))
    monkeypatch.setattr(probe.subprocess, "run", run)
    monkeypatch.setattr(probe.shutil, "which", lambda name: "sdk/bin/" + name)
    assert probe._command("gcloud", "version") == "ok"
    assert run.call_args.args[0] == ("sdk/bin/gcloud.cmd", "version")
