"""Offline checks of the release handoff. Never source the operator environment."""

import os
import re
import shutil
import subprocess
import sys
import urllib.error
from pathlib import Path

import pytest
import yaml

from productivity_intelligence.tokenization import subject_token, tenant_token
from setup import smoke_test
from setup.smoke_test import create_bindings


def test_smoke_uses_the_same_tenant_scoped_tokens_as_the_app(monkeypatch):
    key = "k" * 32
    identity = {"tenant_id": "test-tenant", "subject_id": "test-subject"}
    monkeypatch.setenv("PSEUDONYMIZATION_KEY", key)
    assert create_bindings(identity) == {
        **identity,
        "tenant_token": tenant_token(key, "test-tenant"),
        "subject_token": subject_token(key, "test-tenant", "test-subject"),
    }
    assert set(identity) == {"tenant_id", "subject_id"}
    monkeypatch.delenv("PSEUDONYMIZATION_KEY")
    with pytest.raises(ValueError, match="PSEUDONYMIZATION_KEY"):
        create_bindings(identity)


def test_migration_and_assistant_deployment_environment_matches_consumers():
    deploy = Path("setup/deploy.sh").read_text(encoding="utf-8")
    job = deploy.split("run_migration() {")[1].split("ensure_scheduler_job() {")[0]
    required = set(re.findall(r'required\("(\w+)"\)', Path("setup/migrate.py").read_text()))
    passed = set(re.findall(r'(\w+)=\$\{', job))
    assert required - passed == set()
    assert "TAXONOMY_VERSION=${TAXONOMY_VERSION}" in job
    app = deploy.split("deploy_assistant() {")[1].split("setup_analytics() {")[0]
    assert "ENVIRONMENT=${ENVIRONMENT}" in app
    assert "BIGQUERY_MCP_URL" not in app
    full = deploy.split("  full)")[1].split("    ;;")[0]
    assert full.index("provision.sh") < full.index("identity_setup.py") < full.index("build_images")
    assert full.index("verify_candidate") < full.index("monitoring.sh") < full.index("promote")
    assert "verify) verify_candidate ;;" in deploy


def test_approved_cloud_workflow_installs_dependencies_and_transfers_manifest():
    workflow = yaml.safe_load(Path(".github/workflows/phase5-cloud-validation.yml").read_text())
    steps = workflow["jobs"]["approved-cloud-change"]["steps"]
    commands = [step.get("run", "") for step in steps]
    install = next(i for i, cmd in enumerate(commands) if "requirements-setup.txt" in cmd)
    execute = next(i for i, cmd in enumerate(commands) if "bash setup/phase5.sh" in cmd)
    download = next(i for i, s in enumerate(steps) if "download-artifact" in s.get("uses", ""))
    upload = next(i for i, s in enumerate(steps) if "upload-artifact" in s.get("uses", ""))
    assert install < download < execute < upload
    assert steps[download]["with"]["name"] == steps[upload]["with"]["name"]
    assert "github.sha" in steps[upload]["with"]["name"]
    assert "inputs.build_run_id" in steps[download]["with"]["run-id"]
    for action in ("verify", "promote"):
        assert f'"{action}"' in steps[download]["if"]
    assert "secrets.SMOKE_ID_TOKEN" in steps[execute]["env"]["SMOKE_ID_TOKEN"]
    assert "SMOKE_ID_TOKEN" not in commands[execute]


def run_functions(tmp_path, script):
    bash = shutil.which("bash")
    if os.name == "nt":
        bash = shutil.which(str(Path(os.environ["ProgramFiles"]) / "Git/bin/bash.exe"))
    if not bash:
        pytest.skip("Bash is required for deployment function tests")
    deploy = Path("setup/deploy.sh").read_text(encoding="utf-8")
    functions = deploy[deploy.index("image_by_digest() {"):deploy.index("build_images() {")]
    functions += deploy[deploy.index('VERIFIED_REVISION=""'):deploy.index("rollback() {")]
    rollback = deploy[deploy.index("rollback() {"):].split("\n}", 1)[0] + "\n}"
    return subprocess.run(
        [bash, "--noprofile", "--norc", "-s"],
        input="set -euo pipefail\n" + functions + rollback + "\n" + script,
        cwd=tmp_path,
        env={**os.environ, "TEST_PYTHON": Path(sys.executable).as_posix()},
        text=True,
        capture_output=True,
        # Git Bash launches several native Python processes for a successful promotion.
        timeout=60 if os.name == "nt" else 15,
    )


def test_digest_handoff_rejects_retagged_images_and_missing_manifests(tmp_path):
    # Run the actual functions with a local registry stand-in. No cloud CLI runs.
    result = run_functions(tmp_path, """
PROJECT_ID=test
RELEASE_FILE=release-manifest.txt
BUILD_TAG=commit-a
gcloud() { printf 'sha256:%064d\\n' 1; }
tags() {
  ASSISTANT_IMAGE=registry/app:commit-a
  TOOLBOX_IMAGE=registry/toolbox:commit-a
  MIGRATION_IMAGE=registry/migrate:commit-a
}
tags
pin_images
release_manifest > "$RELEASE_FILE"
tags
verify_release
echo "$MIGRATION_IMAGE"
""")
    assert result.returncode == 0, result.stderr
    assert "registry/migrate@sha256:" in result.stdout
    check = """
PROJECT_ID=test
RELEASE_FILE=release-manifest.txt
BUILD_TAG=commit-a
ASSISTANT_IMAGE=registry/app:commit-a
TOOLBOX_IMAGE=registry/toolbox:commit-a
MIGRATION_IMAGE=registry/migrate:commit-a
gcloud() { printf 'sha256:%064d\\n' 2; }
verify_release
"""
    assert "does not match" in run_functions(tmp_path, check).stderr
    (tmp_path / "release-manifest.txt").unlink()
    assert "is required" in run_functions(tmp_path, check).stderr


def test_rollback_accepts_one_explicit_assistant_revision(tmp_path):
    script = """
PROJECT_ID=test
REGION=region
ASSISTANT_SERVICE_NAME=assistant
gcloud() { echo "$*"; }
"""
    result = run_functions(tmp_path, script + "rollback assistant-00003-abc\n")
    assert result.returncode == 0, result.stderr
    assert "--to-revisions=assistant-00003-abc=100" in result.stdout
    for invalid in ("", "toolbox-00003-abc", "assistant-00003-abc=50,other"):
        result = run_functions(tmp_path, script + f"rollback '{invalid}'\n")
        assert result.returncode != 0
        assert "--to-revisions" not in result.stdout


def test_smoke_requires_verified_tenant_and_owner_before_writes(monkeypatch):
    url = "https://candidate---assistant.example.run.app"
    identity = {"tenant_id": "tenant", "subject_id": "owner"}
    monkeypatch.delenv("SMOKE_ID_TOKEN", raising=False)
    with pytest.raises(ValueError, match="SMOKE_ID_TOKEN"):
        smoke_test.verify_smoke_identity(url, identity)
    monkeypatch.setattr(smoke_test, "request_json", lambda *a, **kw: identity)
    monkeypatch.setenv("SMOKE_ID_TOKEN", "synthetic")
    with pytest.raises(RuntimeError, match="without end-user authentication"):
        smoke_test.verify_smoke_identity(url, identity)

    def request(endpoint, *, token=""):
        assert endpoint == url + "/auth/me"
        if not token:
            raise urllib.error.HTTPError(endpoint, 401, "unauthorized", {}, None)
        assert token == "synthetic"
        return identity

    monkeypatch.setattr(smoke_test, "request_json", request)
    for key in identity:
        monkeypatch.setenv("SMOKE_ID_TOKEN", "synthetic")
        with pytest.raises(RuntimeError, match="does not match"):
            smoke_test.verify_smoke_identity(url, {**identity, key: "wrong"})
    monkeypatch.setenv("SMOKE_ID_TOKEN", "synthetic")
    assert smoke_test.verify_smoke_identity(url, identity) == "synthetic"
    assert "SMOKE_ID_TOKEN" not in os.environ


@pytest.mark.parametrize("marker", ["smoke-test-value", None])
def test_conversational_smoke_authenticates_every_request_and_cleans_up(monkeypatch, marker):
    calls = []

    def request(endpoint, *, method, token, payload=None):
        assert token == "synthetic"
        calls.append((method, endpoint))
        if endpoint.endswith("/run"):
            assert payload["userId"] == "owner"
            assert "smoke-test-value" not in str(payload)
            return [{"content": {"parts": [
                {"functionCall": {
                    "name": "search_notes_semantic" if marker else "get_productivity_trends",
                }},
                {"text": "### Notes\nsmoke-test-value" if marker else "### Productivity analytics"},
            ]}}]
        assert "/users/owner/sessions/" in endpoint

    monkeypatch.setattr(smoke_test, "request_json", request)
    smoke_test.verify_chat_tool_completion(
        "https://candidate.run.app", marker, user_id="owner", token="synthetic"
    )
    assert [method for method, _ in calls] == ["POST", "POST", "DELETE"]
    assert calls[0][1] == calls[-1][1]


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("success", "--to-revisions=assistant-001=100"),
        ("unverified", "does not match the verified revision"),
        ("missing-token", "SMOKE_ID_TOKEN"),
        ("wrong-image", "differs from the approved release"),
        ("failed-smoke", "smoke failed"),
        ("during-smoke", "changed during verification"),
        ("after-smoke", "does not match the verified revision"),
    ],
)
def test_promote_requires_live_verification_of_one_pinned_revision(tmp_path, case, expected):
    # Use the actual parsing and gate functions, with no network or real credentials.
    script = "scenario=" + case + "\n" + r"""
PROJECT_ID=test REGION=region ASSISTANT_SERVICE_NAME=assistant ASSISTANT_SA=test
APP_MODE=full AUTH_MODE=identity_platform SMOKE_ID_TOKEN=synthetic-user-token
BIGQUERY_DATASET=test BIGQUERY_CONNECTION_ID=test DEFAULT_TIMEZONE=UTC
IDENTITY_PLATFORM_PROJECT_ID=test BOOTSTRAP_IDP_SUBJECT=test DEFAULT_TENANT_ID=test
DEMO_SUBJECT_ID=test TOOLBOX_SERVICE_NAME=toolbox SCRIPT_DIR=stub PYTHON_BIN=python_stub
ASSISTANT_IMAGE="registry/app@sha256:$(printf '%064d' 1)"
if [[ "$scenario" == missing-token ]]; then unset SMOKE_ID_TOKEN; fi
gcloud() {
  if [[ "$*" == "run services describe assistant "* && "$*" == *"--format=json" ]]; then
    revision=assistant-001
    if [[ -e changed ]]; then revision=assistant-002; fi
    printf '{"status":{"traffic":[{"tag":"candidate","revisionName":"%s",' "$revision"
    printf '"url":"https://candidate---assistant.example.run.app"}]}}'
  elif [[ "$*" == "run revisions describe "* ]]; then
    if [[ "$scenario" == wrong-image ]]; then echo wrong; else echo "$ASSISTANT_IMAGE"; fi
  elif [[ "$*" == "run services update-traffic "* ]]; then echo "$*"
  elif [[ "$*" == "auth print-identity-token "* ]]; then echo synthetic-toolbox-token
  else echo https://toolbox.run.app
  fi
}
curl() {
  [[ "$*" != *"synthetic-toolbox-token"* ]] || exit 88
  if [[ "$*" == *"readyz"* ]]; then
    echo '{"ready":true,"loaded_agents":[
      "task_agent","analytics_agent","notes_agent","calendar_agent"]}'
  elif [[ "$*" == *"healthz"* ]]; then echo 200
  elif [[ "$*" == *"-H @-"* ]]; then cat >/dev/null
  else echo 403
  fi
}
python_stub() {
  if [[ "$1" == stub/smoke_test.py ]]; then
    [[ "$*" == *"--assistant-url=https://candidate---assistant.example.run.app"* ]]
    [[ "$*" != *"synthetic-user-token"* ]]
    if [[ "$scenario" == failed-smoke ]]; then echo "smoke failed" >&2; return 1; fi
    if [[ "$scenario" == during-smoke ]]; then touch changed; fi
  else "$TEST_PYTHON" "$@"
  fi
}
if [[ "$scenario" != unverified ]]; then verify_candidate; fi
if [[ "$scenario" == after-smoke ]]; then touch changed; fi
promote
"""
    result = run_functions(tmp_path, script)
    assert (result.returncode == 0) == (case == "success"), result.stderr
    assert expected in result.stdout + result.stderr
    assert "synthetic-user-token" not in result.stdout + result.stderr
    if case != "success":
        assert "update-traffic" not in result.stdout


@pytest.mark.parametrize(
    ("scenario", "expected"),
    [
        ("ok", ["gate", "smoke", "traffic"]),
        ("invalid", ["gate"]),
        ("drift", ["gate", "smoke"]),
        ("smoke_failure", ["gate", "smoke"]),
        ("no_restore", []),
        ("demo", []),
        ("lean", []),
    ],
)
def test_runtime_promotion_checks_evidence_before_smoke_and_traffic(tmp_path, scenario, expected):
    (tmp_path / "probe.json").touch()
    if scenario != "no_restore":
        (tmp_path / "restore.json").touch()
    script = f"scenario={scenario}\n" + """
AUTH_MODE=identity_platform
if [[ "$scenario" == demo ]]; then AUTH_MODE=disabled; fi
ENVIRONMENT=production
COST_PROFILE=production
if [[ "$scenario" == lean ]]; then COST_PROFILE=lean; fi
APP_MODE=full
SMOKE_ID_TOKEN=fixture
BUILD_TAG=approved
REPO_ROOT="$PWD"
PYTHON_BIN=offline_gate
candidate_target() { echo "app-001 https://candidate---app.run.app"; }
offline_gate() {
  expected="-P -m setup.runtime_release --probe probe.json --restore restore.json"
  [[ "$*" == "$expected --commit approved --revision app-001" ]] || return 2
  echo gate
  [[ "$scenario" != invalid ]]
}
verify_candidate() {
  echo smoke
  VERIFIED_REVISION=app-001
  if [[ "$scenario" == drift ]]; then VERIFIED_REVISION=app-002; fi
  [[ "$scenario" != smoke_failure ]]
}
promote() { echo traffic; }
runtime_promote probe.json restore.json
"""
    result = run_functions(tmp_path, script)
    assert (result.returncode == 0) == (scenario == "ok"), result.stderr
    assert result.stdout.splitlines() == expected
