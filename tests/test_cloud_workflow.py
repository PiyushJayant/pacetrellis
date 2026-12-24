"""Exercise the protected workflow's input gate and evidence handling entirely offline."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOW = yaml.safe_load(Path(".github/workflows/cloud-validation.yml").read_text())
JOB = WORKFLOW["jobs"]["approved-cloud-change"]
STEPS = JOB["steps"]
INPUTS = WORKFLOW.get("on", WORKFLOW.get(True))["workflow_dispatch"]["inputs"]
CHECK = "Validate approved action and stage"
MATERIALIZE = "Materialize protected rollout evidence"
PROMOTE = "Apply one independently approved stage"
PROBE = "Probe the approved candidate"
DOCUMENTS = ("change", "baseline", "probe", "restore", "load", "cleanup")


def _step(name):
    return next(s for s in STEPS if s.get("name") == name)


def _bash(tmp_path, script, **env):
    executable = (
        shutil.which(str(Path(os.environ["ProgramFiles"]) / "Git/bin/bash.exe"))
        if os.name == "nt"
        else shutil.which("bash")
    )
    if not executable:
        raise pytest.skip.Exception("Bash is required for workflow script tests")
    minimal = {key: os.environ[key] for key in ("PATH", "SystemRoot", "TEMP") if key in os.environ}
    return subprocess.run(
        [executable, "--noprofile", "--norc", "-s"],
        cwd=tmp_path,
        capture_output=True,
        env={**minimal, **env},
        input='set -euo pipefail\nRUNNER_TEMP="$PWD"\n' + script,
        text=True,
        timeout=20,
    )


def test_probe_is_separate_private_and_short_lived():
    assert JOB["environment"] == "billing-enabled-production"
    assert "env" not in WORKFLOW and "env" not in JOB
    assert WORKFLOW["concurrency"]["cancel-in-progress"] is False
    assert INPUTS["percent"] == {
        "type": "choice",
        "options": ["none", "5", "25", "100"],
        "required": True,
        "default": "none",
        "description": "Approved candidate traffic percentage for runtime-promote only",
    }
    assert {"runtime-probe", "runtime-promote", "promote"} <= set(INPUTS["action"]["options"])
    assert STEPS[0] == _step(CHECK)
    probe = _step(PROBE)
    upload = _step("Transfer private probe evidence for review")
    assert (
        probe["if"]
        == upload["if"]
        == "inputs.action == 'runtime-probe' && github.event.repository.private"
    )
    assert 'runtime-probe "$RUNNER_TEMP/probe.json" >/dev/null' in probe["run"]
    assert set(probe["env"]) == {"SMOKE_ID_TOKEN", "ASSISTANT_INVOKER_TOKEN"}
    assert "runtime-promote" not in probe["run"]
    assert upload["with"]["retention-days"] == 1
    assert upload["with"]["if-no-files-found"] == "error"
    assert upload["with"]["path"].endswith("/probe.json")
    assert STEPS.index(probe) < STEPS.index(upload)
    assert all("$" + "{{" not in s.get("run", "") for s in STEPS)


@pytest.mark.parametrize(
    ("action", "percent", "private", "revision", "ok"),
    [
        ("runtime-promote", "none", "true", "", False),
        ("runtime-promote", "05", "true", "", False),
        ("runtime-promote", "5", "true", "", True),
        ("runtime-promote", "25", "true", "", True),
        ("runtime-promote", "100", "true", "", True),
        ("runtime-probe", "none", "true", "", True),
        ("runtime-probe", "none", "false", "", False),
        ("runtime-probe", "5", "true", "", False),
        ("promote", "5", "true", "", False),
        ("promote", "none", "true", "", True),
        ("rollback", "none", "true", "assistant-00001", True),
        ("rollback", "none", "true", "", False),
        ("rollback", "none", "true", "--invalid", False),
        ("cleanup", "none", "true", "", False),
    ],
)
def test_rollout_stage_gate_runs_before_auth(tmp_path, action, percent, private, revision, ok):
    result = _bash(
        tmp_path,
        _step(CHECK)["run"],
        APPROVED_ACTION=action,
        PERCENT=percent,
        PRIVATE_REPOSITORY=private,
        REVISION=revision,
    )
    assert (result.returncode == 0) is ok, result.stderr


def _inputs():
    secrets = {
        f"ROLLOUT_{key.upper()}_JSON": '{"synthetic":"private ' + key + ' %s"}' + ("\n" * i)
        for i, key in enumerate(DOCUMENTS)
    }
    for name in ("BASELINE", "CHANGE"):
        data = secrets[f"ROLLOUT_{name}_JSON"].encode()
        secrets[f"ROLLOUT_{name}_SHA256"] = hashlib.sha256(data).hexdigest()
    return secrets


def test_evidence_and_approval_hashes_are_scoped_to_their_own_steps():
    materialize, promote = _step(MATERIALIZE), _step(PROMOTE)
    auth = next(s for s in STEPS if "google-github-actions/auth" in s.get("uses", ""))
    assert STEPS.index(materialize) < STEPS.index(auth) < STEPS.index(promote)
    assert materialize["if"] == promote["if"] == "inputs.action == 'runtime-promote'"
    assert set(materialize["env"]) == set(_inputs())
    for name in _inputs():
        users = [s for s in STEPS if name in s.get("env", {})]
        assert users == ([materialize] if name.endswith("_JSON") else [materialize, promote])
        for step in users:
            assert step["env"][name] == "$" + "{{ secrets." + name + " }}"
    assert "runtime-probe" not in promote["run"]
    assert (
        'bash setup/cloud_operations.sh runtime-promote "$bundle" "$BUILD_RUN_ID" "$PERCENT"'
        in promote["run"]
    )
    assert "inputs.build_run_id" in promote["env"]["BUILD_RUN_ID"]
    assert "inputs.percent" in promote["env"]["PERCENT"]
    assert "secrets.SMOKE_ID_TOKEN" in promote["env"]["SMOKE_ID_TOKEN"]


# Observe the export list at the first subprocess and the final hash check.
_CAPTURE = r"""
PATH="/usr/bin:$PATH"
assert_isolated() {
  if compgen -e | grep -q '^ROLLOUT_'; then exit 70; fi
}
mkdir() { assert_isolated; command mkdir "$@"; }
sha256sum() { assert_isolated; command sha256sum "$@"; }
"""


def test_bundle_preserves_bytes_without_subprocess_or_log_disclosure(tmp_path):
    secrets = _inputs()
    result = _bash(tmp_path, _CAPTURE + _step(MATERIALIZE)["run"], **secrets)
    assert result.returncode == 0, result.stderr
    assert not result.stdout and not result.stderr
    directory = tmp_path / "approved-rollout"
    assert sorted(p.name for p in directory.iterdir()) == sorted(f"{n}.json" for n in DOCUMENTS)
    for name in DOCUMENTS:
        path = directory / f"{name}.json"
        assert path.read_bytes() == secrets[f"ROLLOUT_{name.upper()}_JSON"].encode()
        if os.name != "nt":
            assert path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("ROLLOUT_CHANGE_JSON", '{"synthetic":"private changed"}'),
        ("ROLLOUT_BASELINE_SHA256", "a" * 64),
        ("ROLLOUT_CHANGE_SHA256", "abc"),
        ("ROLLOUT_PROBE_JSON", ""),
        ("ROLLOUT_LOAD_JSON", ""),
        ("ROLLOUT_CLEANUP_JSON", ""),
        ("ROLLOUT_RESTORE_JSON", ""),
    ],
)
def test_missing_or_tampered_approval_input_fails_without_disclosure(tmp_path, key, value):
    secrets = {**_inputs(), key: value}
    result = _bash(tmp_path, _CAPTURE + _step(MATERIALIZE)["run"], **secrets)
    assert result.returncode != 0
    assert "private" not in result.stdout + result.stderr


def test_cloud_auth_requires_review_and_is_skipped_for_plans():
    options = set(INPUTS["action"]["options"])
    assert {"monitoring-plan", "dr-plan"} <= options
    auth = next(s for s in STEPS if "google-github-actions/auth" in s.get("uses", ""))
    setup_sdk = next(s for s in STEPS if "google-github-actions/setup-gcloud" in s.get("uses", ""))
    materialize_env = _step("Materialize protected deployment configuration")
    review = _step("Check reviewer-installed scope before cloud authentication")
    assert auth["if"] == setup_sdk["if"] == review["if"]
    assert "!contains(inputs.action, '-plan')" in auth["if"]
    assert "secrets.CLOUD_APPROVAL_JSON" in review["env"]["APPROVAL"]
    assert 'verify_operation "$ACTION"' in review["run"]
    assert "if" not in materialize_env
    deployment_secret = materialize_env["env"]["CLOUD_DEPLOYMENT_ENV_FILE"]
    assert "secrets.CLOUD_DEPLOYMENT_ENV_FILE" in deployment_secret
    assert STEPS.index(_step(CHECK)) < STEPS.index(materialize_env)
    assert STEPS.index(materialize_env) < STEPS.index(review) < STEPS.index(auth)


def test_hosted_check_name_is_protected_and_scoped_to_full_review_and_execution():
    key = "SHUTDOWN_UPTIME_NAME"
    assert key not in INPUTS and key not in JOB.get("env", {})
    steps = [step for step in STEPS if key in step.get("env", {})]
    assert steps == [
        _step("Check reviewer-installed scope before cloud authentication"),
        _step("Execute approved billing-gated action"),
    ]
    for step in steps:
        assert step["env"][key] == (
            "${{ inputs.action == 'full' && secrets.SHUTDOWN_UPTIME_NAME || '' }}"
        )


def test_approval_inputs_never_come_from_release_artifact_or_workflow_inputs():
    excluded = {
        "cleanup", "security", "privacy", "privacy-erase",
        "cdc-provision", "cdc-start", "cdc-pause", "cdc-reconcile", "cdc-status",
    }
    assert excluded.isdisjoint(set(INPUTS["action"]["options"]))
    install_manifest = _step("Install only the manifest")
    assert "release-manifest.txt" in install_manifest["run"]
    assert "approved-rollout" not in install_manifest["run"]
    materialize = _step(MATERIALIZE)
    assert "approved-release" not in materialize["run"]
    assert all(
        value.startswith("$" + "{{ secrets.ROLLOUT_")
        for value in materialize["env"].values()
    )
