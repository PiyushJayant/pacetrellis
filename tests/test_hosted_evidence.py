"""Exercise hosted evidence binding with synthetic protected records and GitHub replies."""

import hashlib
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from setup import hosted_evidence as hosted

SHA = "a" * 40
REPO = hosted.maintainer.REPOSITORY
CI = "101"
BUILD = "202"


@pytest.fixture
def evidence(tmp_path, monkeypatch):
    request = {
        "release": SHA, "action": "deploy", "ci_run_id": CI, "build_run_id": BUILD,
        "resources": {
            "REGION": "us-central1", "GOOGLE_CLOUD_PROJECT": "test-project", "AR_REPO": "images",
            "ASSISTANT_SERVICE_NAME": "assistant", "TOOLBOX_SERVICE_NAME": "toolbox",
            "MIGRATION_JOB_NAME": "migrate",
        },
    }
    images = [
        f"us-central1-docker.pkg.dev/test-project/images/{name}@sha256:{'b' * 64}"
        for name in ("assistant", "toolbox", "migrate", "toolbox-dispatch")
    ]
    manifest = tmp_path / "release-manifest.txt"
    data = "\n".join([SHA, *images, ""]).encode()
    manifest.write_bytes(data)
    approval = {
        "schema": hosted.maintainer.SCHEMA,
        "evidence": {"ci": "f" * 64, "protected_build": hashlib.sha256(data).hexdigest()},
    }
    ci = {
        "id": int(CI), "head_sha": SHA, "head_branch": "main", "event": "workflow_dispatch",
        "head_repository": {"full_name": REPO}, "repository": {"full_name": REPO},
        "path": ".github/workflows/ci.yml", "status": "completed", "conclusion": "success",
        "run_attempt": 1,
    }
    build = {
        **ci, "id": int(BUILD), "path": ".github/workflows/cloud-validation.yml",
        "display_title": f"Cloud validation build at {SHA}",
    }
    job = {
        "run_id": int(CI), "run_attempt": 1, "name": "test", "head_sha": SHA,
        "status": "completed", "conclusion": "success",
        "steps": [
            {"name": name, "status": "completed", "conclusion": "success"}
            for name in sorted(hosted.REQUIRED_STEPS)
        ],
    }
    jobs = {"total_count": 1, "jobs": [job]}
    calls = []

    def fake_lookup(args, *, env, stderr, timeout):
        assert set(env) == {"PATH", "GH_TOKEN", "HOME"}
        assert env["GH_TOKEN"] == "fixture" and "fixture" not in str(args)
        assert stderr == subprocess.DEVNULL and timeout > 0
        assert args[:-1] == ["gh", "api", "--hostname", "github.com"]
        prefix = f"repos/{REPO}/actions/runs/"
        assert args[-1].startswith(prefix)
        calls.append(args[-1][len(prefix):])
        return json.dumps({
            CI: ci, BUILD: build, f"{CI}/jobs?filter=latest&per_page=100": jobs,
        }[calls[-1]]).encode()

    def preflight(action, *, preflight):
        assert preflight and action == request["action"]
        calls.append("preflight")

    for key, val in {
        "GITHUB_ACTIONS": "true", "GITHUB_SHA": SHA, "CLOUD_APPROVAL_SHA256": "c" * 64,
        "GH_TOKEN": "fixture", "HOME": str(tmp_path),
    }.items():
        monkeypatch.setenv(key, val)
    monkeypatch.setattr(hosted.guard, "ROOT", tmp_path)
    monkeypatch.setattr(hosted.guard, "verify_operation", preflight)
    monkeypatch.setattr(hosted.guard, "_reviewed_bytes", lambda _: json.dumps(approval).encode())
    monkeypatch.setattr(hosted.maintainer, "load_request", lambda record: request)
    monkeypatch.setattr(hosted.subprocess, "check_output", fake_lookup)
    return SimpleNamespace(
        request=request, approval=approval, manifest=manifest, ci=ci, build=build, job=job,
        jobs=jobs, calls=calls,
    )


def test_hosted_gate_uses_protected_records_before_authentication():
    workflow = yaml.safe_load(Path(".github/workflows/cloud-validation.yml").read_bytes())
    job = workflow["jobs"]["approved-cloud-change"]
    steps = job["steps"]
    auth = next(i for i, s in enumerate(steps) if "google-github-actions/auth" in s.get("uses", ""))
    gate = steps[auth - 1]
    script = gate["run"]
    assert gate["if"] == steps[auth]["if"]
    assert gate["env"]["CI_LOOKUP_TOKEN"] == "${{ github.token }}"
    assert gate["env"]["REQUEST"] == "${{ secrets.CLOUD_REQUEST_JSON }}"
    assert gate["env"]["BUILD_RUN_ID"] == "${{ inputs.build_run_id }}"
    assert "ci_run_id" not in str(workflow.get("on", workflow.get(True)))
    assert "build|migrate|deploy|verify) check_hosted_release=true" in script
    assert 'setup/hosted_evidence.py "$ACTION" "$BUILD_RUN_ID"' in script
    before, after = script.split("setup/hosted_evidence.py")
    assert 'verify_operation "$ACTION" --preflight' in before
    assert 'verify_operation "$ACTION" --preflight' in after
    ci = yaml.safe_load(Path(".github/workflows/ci.yml").read_bytes())
    assert hosted.REQUIRED_STEPS <= {s.get("name") for s in ci["jobs"]["test"]["steps"]}


@pytest.mark.parametrize("action", ["build", "deploy", "migrate", "verify"])
@pytest.mark.parametrize("event", ["push", "workflow_dispatch"])
def test_matching_hosted_runs(evidence, action, event):
    evidence.request["action"] = action
    evidence.ci["event"] = event
    if action == "build":
        evidence.request.pop("build_run_id")
        evidence.approval["evidence"].pop("protected_build")
        evidence.manifest.unlink()
    hosted.verify(action, "" if action == "build" else BUILD)
    assert evidence.calls == [
        "preflight", *([] if action == "build" else [BUILD]),
        CI, f"{CI}/jobs?filter=latest&per_page=100",
    ]


@pytest.mark.parametrize(("where", "key", "value"), [
    ("ci", "event", "pull_request"), ("ci", "id", 999), ("ci", "status", "queued"),
    ("ci", "path", ".github/workflows/cloud-validation.yml"),
    ("ci", "run_attempt", 2), ("ci", "head_sha", "c" * 40), ("ci", "head_branch", "other"),
    ("ci", "head_repository", {"full_name": "fork/project"}),
    ("ci", "repository", {"full_name": "fork/project"}), ("ci", "conclusion", "skipped"),
    ("build", "id", 100), ("build", "event", "push"), ("build", "conclusion", "failure"),
    ("build", "head_branch", "other"),
    ("build", "display_title", f"Cloud validation full at {SHA}"),
    ("build", "head_sha", "a" * 39), ("build", "path", ".github/workflows/ci.yml"),
    ("jobs", "total_count", 2), ("jobs", "jobs", []), ("job", "name", "other"),
    ("job", "conclusion", "skipped"), ("job", "run_id", 202), ("job", "head_sha", "c" * 40),
    ("job", "run_attempt", 9), ("job", "steps", []),
    ("request", "build_run_id", "303"), ("request", "ci_run_id", "../../bad"),
    ("request", "release", "c" * 40), ("approval", "schema", "operation/v1"),
])
def test_untrusted_or_incomplete_evidence_blocks_auth(evidence, where, key, value):
    getattr(evidence, where)[key] = value
    with pytest.raises(ValueError):
        hosted.verify("deploy", BUILD)


def test_skipped_step_is_not_success(evidence):
    evidence.job["steps"][0]["conclusion"] = "skipped"
    with pytest.raises(ValueError):
        hosted.verify("deploy", BUILD)


@pytest.mark.parametrize("change", ["digest", "scope", "order", "newline", "revision"])
def test_manifest_substitution_rejected_before_lookup(evidence, change):
    data = evidence.manifest.read_bytes()
    data = {
        "digest": data.replace(b"b" * 64, b"d" * 64),
        "scope": data.replace(b"test-project", b"wrong-project"),
        "order": data.replace(b"toolbox-dispatch", b"toolbox"),
        "newline": data.replace(b"\n", b"\r\n"),
        "revision": data.replace(SHA.encode(), b"e" * 40),
    }[change]
    evidence.manifest.write_bytes(data)
    if change != "digest":
        evidence.approval["evidence"]["protected_build"] = hashlib.sha256(data).hexdigest()
    with pytest.raises(ValueError):
        hosted.verify("deploy", BUILD)
    assert evidence.calls == ["preflight"]


def test_hosted_evidence_disabled_outside_workflow(evidence, monkeypatch):
    monkeypatch.delenv("GITHUB_ACTIONS")
    with pytest.raises(ValueError):
        hosted.verify("deploy", BUILD)
    assert not evidence.calls
