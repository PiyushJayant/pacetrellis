"""Offline staging probe tests proving separation and promotion ineligibility."""

from __future__ import annotations

import hashlib
import json
import sys
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest

from setup import candidate_probe, runtime_release, staging_probe

SHA = "a" * 40
DIGEST = "sha256:" + "b" * 64
STAGING_HOST = "staging---assistant-stg.example.run.app"
PROD_HOST = "candidate---assistant-prod.example.run.app"
STAGING_TOKEN = "staging.id.token"
STAGING_INVOKER = "staging.invoker.token"
PAYLOADS = {
    "/api/console/overview": {"goals": [], "updated_at": "2026-12-20T00:00:00Z"},
    "/api/approvals": {"approvals": [{
        "approval_id": "44444444-4444-4444-8444-444444444444",
        "operation": "delete_note",
        "ids": [7],
        "state": "pending",
        "status": None,
        "expires_at": "2027-01-01T00:05:00Z",
        "targets": [{"id": 7, "title": "Study notes", "kind": "note"}],
    }]},
    "/api/watches": {"subscriptions": [{
        "source": "task", "muted": True, "timezone": "UTC", "quiet_start": None, "quiet_end": None,
    }]},
    "/api/bookings": {"bookings": []},
    "/api/console/tasks": {"tasks": [], "next_before_id": None},
}


@pytest.fixture
def staging_env(approved_operation, monkeypatch):
    for name, value in {
        **staging_probe.GATES,
        "CLOUD_APPROVED_ACTION": "staging-probe",
        "CLOUD_APPROVED_PROJECT": "staging-project",
        "GOOGLE_CLOUD_PROJECT": "staging-project",
        "STAGING_PROJECT": "staging-project",
        "PRODUCTION_PROJECT": "prod-project",
        "STAGING_ASSISTANT_HOST": STAGING_HOST,
        "PRODUCTION_ASSISTANT_HOST": PROD_HOST,
        "STAGING_SMOKE_ID_TOKEN": STAGING_TOKEN,
        "STAGING_ASSISTANT_INVOKER_TOKEN": STAGING_INVOKER,
        "PROBE_MAX_READ_LATENCY_MS": "2000",
    }.items():
        monkeypatch.setenv(name, value)
    http = MagicMock()
    monkeypatch.setattr(candidate_probe, "HTTPSConnection", http)
    response = http.return_value.getresponse.return_value
    response.status = 200
    response.headers.get_content_type.return_value = "application/json"
    response.read.side_effect = [json.dumps(data).encode() for data in PAYLOADS.values()]
    return http


def test_staging_plan_makes_no_network_calls(monkeypatch, capsys):
    http = MagicMock(side_effect=AssertionError("unexpected network call"))
    monkeypatch.setattr(candidate_probe, "HTTPSConnection", http)
    monkeypatch.setattr(sys, "argv", ["staging_probe"])
    staging_probe.main()
    result = json.loads(capsys.readouterr().out)
    assert result["mode"] == "plan"
    assert result["evidence_type"] == "staging_runtime_probe"
    assert result["environment"] == "staging"
    assert result["promotion_eligible"] is False
    assert result["cloud_accessed"] is False and result["passed"] is False
    assert result["checks"] == []
    http.assert_not_called()


def test_staging_default_is_ignored_exclusive_and_checked_before_transport(
    staging_env, monkeypatch, tmp_path,
):
    assert "staging-probe.json" in (candidate_probe.ROOT / ".gitignore").read_text().splitlines()
    monkeypatch.setattr(candidate_probe, "ROOT", tmp_path)
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "staging-probe.json"
    argv = ["probe", "--check-evidence", "--evidence", path.name]
    monkeypatch.setattr(sys, "argv", argv)
    staging_probe.main()
    assert not path.exists()
    staging_env.assert_not_called()
    argv[1] = "--execute"
    staging_probe.main()
    previous = path.read_bytes()
    assert json.loads(previous)["promotion_eligible"] is False
    assert staging_env.call_count == 5
    for name in (path.name, "runtime-probe.json", "tracked.json"):
        argv[-1] = name
        with pytest.raises(SystemExit) as stop:
            staging_probe.main()
        assert stop.value.code == 2
    assert path.read_bytes() == previous and staging_env.call_count == 5
    assert not (tmp_path / "runtime-probe.json").exists()


def test_staging_rejects_redirected_parent_before_probe(monkeypatch, tmp_path):
    from pathlib import Path

    folder = tmp_path / "directory"
    folder.mkdir()
    resolve = Path.resolve

    def redirected(path, **kwargs):
        # Simulate a symlinked parent even where creating symlinks requires privileges.
        if path == folder:
            return tmp_path
        return resolve(path, **kwargs)

    monkeypatch.setattr(Path, "resolve", redirected)
    monkeypatch.setattr(staging_probe, "staging_probe", lambda _: pytest.fail("provider called"))
    path = folder / "probe.json"
    monkeypatch.setattr(sys, "argv", ["probe", "--execute", "--evidence", str(path)])
    with pytest.raises(SystemExit) as stop:
        staging_probe.main()
    assert stop.value.code == 2 and not path.exists()


def test_staging_execute_checks_all_five_paths_without_leaking_secrets(staging_env):
    result = staging_probe.staging_probe(True)
    assert result["passed"] is True and result["failure"] is None
    assert result["environment"] == "staging"
    assert result["evidence_type"] == "staging_runtime_probe"
    assert result["promotion_eligible"] is False
    assert [check["path"] for check in result["checks"]] == list(candidate_probe.PATHS)
    rendered = json.dumps(result)
    for sensitive in (STAGING_HOST, STAGING_TOKEN, STAGING_INVOKER, "staging-project", "UTC"):
        assert sensitive not in rendered
    assert staging_env.call_count == staging_env.return_value.close.call_count == 5
    staging_env.assert_called_with(STAGING_HOST, timeout=5)
    for call, path in zip(staging_env.return_value.request.call_args_list, PAYLOADS, strict=True):
        assert call.args == ("GET", path)
        assert call.kwargs["headers"]["Authorization"] == "Bearer " + STAGING_TOKEN
        assert call.kwargs["headers"]["X-Serverless-Authorization"] == "Bearer " + STAGING_INVOKER


@pytest.mark.parametrize("name,value", [
    ("ENVIRONMENT", "production"),
    ("COST_PROFILE", "production"),
    ("STAGING_PROJECT", "other-project"),
    ("PRODUCTION_PROJECT", "staging-project"),
    ("PRODUCTION_PROJECT", ""),
    ("PRODUCTION_ASSISTANT_HOST", ""),
    ("STAGING_ASSISTANT_INVOKER_TOKEN", ""),
    ("STAGING_ASSISTANT_INVOKER_TOKEN", STAGING_TOKEN),
    ("STAGING_ASSISTANT_HOST", PROD_HOST),
    ("STAGING_ASSISTANT_HOST", "https://" + STAGING_HOST),
    ("STAGING_SMOKE_ID_TOKEN", "bad token"),
    ("STAGING_ASSISTANT_INVOKER_TOKEN", "bad invoker"),
    ("CLOUD_APPROVED_ACTION", "runtime-probe"),
    ("PROBE_MAX_READ_LATENCY_MS", "5001"),
])
def test_staging_rejects_production_or_colliding_settings_before_network(
    staging_env, monkeypatch, name, value
):
    monkeypatch.setenv(name, value)
    result = staging_probe.staging_probe(True)
    assert not result["passed"] and result["failure"] == "gate"
    assert result["cloud_accessed"] is False and result["promotion_eligible"] is False
    staging_env.assert_not_called()


def test_staging_never_falls_back_to_production_smoke_token(staging_env, monkeypatch):
    monkeypatch.delenv("STAGING_SMOKE_ID_TOKEN")
    monkeypatch.setenv("SMOKE_ID_TOKEN", "prod.smoke.token")
    result = staging_probe.staging_probe(True)
    assert not result["passed"] and result["failure"] == "gate"
    staging_env.assert_not_called()


def test_staging_response_latency_and_transport_failures_are_redacted(staging_env, monkeypatch):
    read = staging_env.return_value.getresponse.return_value.read
    read.side_effect = [b'{"secret":"value"}', TimeoutError(STAGING_TOKEN)]
    for expected in ("response", "transport"):
        result = staging_probe.staging_probe(True)
        assert result["failure"] == expected and STAGING_TOKEN not in json.dumps(result)
        assert "secret" not in json.dumps(result)
    read.side_effect = [json.dumps(PAYLOADS["/api/console/overview"]).encode()]
    monkeypatch.setattr(candidate_probe.time, "monotonic", iter([0, 3]).__next__)
    slow = staging_probe.staging_probe(True)
    assert slow["failure"] == "latency" and slow["checks"][0]["latency_ms"] == 3000


def test_staging_evidence_is_ineligible_for_production_promotion(
    staging_env, monkeypatch, tmp_path
):
    monkeypatch.setenv("REGION", "us-central1")
    monkeypatch.setenv("AR_REPO", "test-repo")
    monkeypatch.setenv("ASSISTANT_SERVICE_NAME", "assistant")
    monkeypatch.setenv("TOOLBOX_SERVICE_NAME", "toolbox")
    monkeypatch.setenv("MIGRATION_JOB_NAME", "migrate")
    registry = "us-central1-docker.pkg.dev/staging-project/test-repo"
    names = ("assistant", "toolbox", "migrate", "toolbox-dispatch")
    manifest = tmp_path / "release-manifest.txt"
    manifest.write_text(
        f"{SHA}\n" + "".join(f"{registry}/{name}@{DIGEST}\n" for name in names),
        encoding="utf-8",
        newline="\n",
    )
    monkeypatch.setattr(candidate_probe, "ROOT", tmp_path)
    monkeypatch.setattr(runtime_release, "release_manifest", lambda _: (
        hashlib.sha256(manifest.read_bytes()).hexdigest(), []
    ))
    evidence = staging_probe.staging_probe(True)
    assert evidence["passed"] is True and evidence["promotion_eligible"] is False
    # Even if release fields are copied onto staging evidence, promotion must reject it.
    evidence.update(
        release_sha=SHA,
        candidate_revision="assistant-00001",
        release_manifest_sha256=hashlib.sha256(manifest.read_bytes()).hexdigest(),
    )
    path = tmp_path / "staging-probe.json"
    path.write_text(json.dumps(evidence), encoding="utf-8")
    with pytest.raises(ValueError, match="Evidence rejected"):
        runtime_release._probe(path, "assistant-00001", SHA, datetime.now(UTC))
