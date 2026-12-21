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
    assert "if production_release; then" in full
    assert "else\n      promote\n    fi" in full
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
    assert "secrets.RUNTIME_RESTORE_JSON" in steps[execute]["env"]["RUNTIME_RESTORE_JSON"]
    approved = commands[execute]
    assert approved.index("runtime-probe") < approved.index("runtime-promote")
    assert "runtime-restore.json" in approved
    assert ".head_sha == $sha" in commands[download - 1]


def run_functions(tmp_path, script):
    bash = shutil.which("bash")
    if os.name == "nt":
        bash = shutil.which(str(Path(os.environ["ProgramFiles"]) / "Git/bin/bash.exe"))
    if not bash:
        pytest.skip("Bash is required for deployment function tests")
    deploy = Path("setup/deploy.sh").read_text(encoding="utf-8")
    functions = deploy[
        deploy.index("production_release() {"):deploy.index('if [[ "${ACTION}" == "promote"')
    ]
    functions += deploy[
        deploy.index("release_commit() {"):deploy.index('if [[ "${ACTION}" =~ ^(build')
    ]
    functions += deploy[deploy.index("image_exists() {"):deploy.index("deploy_toolbox() {")]
    functions += deploy[
        deploy.index("assistant_revision() {"):deploy.index("deploy_assistant() {")
    ]
    functions += deploy[deploy.index('VERIFIED_REVISION=""'):deploy.index("rollback() {")]
    rollback = deploy[deploy.index("rollback() {"):].split("\n}", 1)[0] + "\n}"
    return subprocess.run(
        [bash, "--noprofile", "--norc", "-s"],
        input="set -euo pipefail\nENVIRONMENT=demo COST_PROFILE=demo\n"
        + functions + rollback + "\n" + script,
        cwd=tmp_path,
        env={**os.environ, "TEST_PYTHON": Path(sys.executable).as_posix()},
        text=True,
        capture_output=True,
        # Git Bash launches several native Python processes for a successful promotion.
        timeout=60 if os.name == "nt" else 15,
    )


@pytest.mark.parametrize(
    "scenario",
    ["clean", "no-head", "bad-sha", "status-error", "subdir", "modified", "staged", "untracked"],
)
def test_release_binds_clean_checkout_to_exact_head(tmp_path, scenario):
    script = f"scenario={scenario}\n" + r"""
REPO_ROOT="$PWD"
head=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
GITHUB_SHA="$head"
if [[ "$scenario" == bad-sha ]]; then GITHUB_SHA=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb; fi
git() {
  if [[ "$*" == *"--show-prefix" ]]; then
    if [[ "$scenario" == subdir ]]; then echo "other/"; fi
  elif [[ "$*" == *"rev-parse HEAD" ]]; then
    if [[ "$scenario" == no-head ]]; then return 128; fi
    echo "$head"
  elif [[ "$*" == *"status --porcelain=v1 --untracked-files=all --ignore-submodules=none" ]]; then
    case "$scenario" in
      status-error) return 128 ;;
      modified) echo ' M changed.py' ;;
      staged) echo 'M  staged.py' ;;
      untracked) echo '?? new.py' ;;
    esac
  else
    return 42
  fi
}
BUILD_TAG="$(release_commit)"
echo "$BUILD_TAG"
"""
    result = run_functions(tmp_path, script)
    assert (result.returncode == 0) == (scenario == "clean"), result.stderr
    assert result.stdout.strip() == ("a" * 40 if scenario == "clean" else "")


def test_submit_uses_one_commit_snapshot_and_every_image_config(tmp_path):
    source = tmp_path / "committed"
    source.mkdir()
    for name in ("assistant", "migrate", "toolbox", "dispatch-toolbox"):
        config = f"cloudbuild.{name}.yaml"
        shutil.copy(config, source / config)
        dockerfile = "Dockerfile" if name == "assistant" else f"Dockerfile.{name}"
        parsed = yaml.safe_load(Path(config).read_text())
        assert dockerfile in parsed["steps"][0]["args"]
        assert parsed["images"] == ["${_IMAGE_URI}"]
    script = r"""
REPO_ROOT="$PWD" PROJECT_ID=test SKIP_EXISTING_IMAGES=false
RELEASE_FILE=release-manifest.txt
BUILD_TAG=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
ASSISTANT_IMAGE=registry/app:$BUILD_TAG
TOOLBOX_IMAGE=registry/toolbox:$BUILD_TAG
MIGRATION_IMAGE=registry/migrate:$BUILD_TAG
DISPATCH_TOOLBOX_IMAGE=registry/toolbox-dispatch:$BUILD_TAG
git() {
  [[ "$*" == *"archive --format=tar $BUILD_TAG" ]] || return 12
  tar -cf - -C committed .
}
release_commit() { echo "$BUILD_TAG"; }
gcloud() {
  if [[ "$1" == builds ]]; then
    [[ "$3" != "$PWD" && -f "${5#--config=}" && "$5" == "--config=$3/cloudbuild."* ]]
    echo "$3"
  elif [[ "$1" == artifacts ]]; then
    printf 'sha256:%064d\n' 1
  else
    return 42
  fi
}
build_images
"""
    result = run_functions(tmp_path, script)
    assert result.returncode == 0, result.stderr
    snapshots = result.stdout.splitlines()
    assert len(snapshots) == 4 and len(set(snapshots)) == 1
    assert len((tmp_path / "release-manifest.txt").read_text().splitlines()) == 5


@pytest.mark.parametrize("action", ["build", "verify", "full", "promote"])
def test_billing_lookups_never_receive_the_user_token(tmp_path, action):
    wrapper = Path("setup/phase5.sh").read_text(encoding="utf-8")
    # Omit the common.sh import. Billing checks and the deploy entry point are stubs.
    script = f"set -- {action}\n" + """
SCRIPT_DIR=fixture
PROJECT_ID=test ENABLE_BILLABLE_PHASE=true BILLING_ACK=I_ACKNOWLEDGE_GCP_CHARGES
export SMOKE_ID_TOKEN=synthetic
require_command() { :; }
gcloud() {
  if printenv SMOKE_ID_TOKEN >/dev/null; then return 42; fi
  if [[ "$1" == billing ]]; then echo true; else echo test; fi
}
bash() {
  [[ "$1" == fixture/deploy.sh && "$2" == "$ACTION" ]] || return 42
  if [[ "$2" == build ]]; then
    if printenv SMOKE_ID_TOKEN >/dev/null; then return 43; fi
  else
    [[ "$(printenv SMOKE_ID_TOKEN)" == synthetic ]] || return 44
  fi
  echo "delegated"
}
""" + wrapper[wrapper.index("export -n SMOKE_ID_TOKEN"):]
    result = run_functions(tmp_path, script)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "delegated"


@pytest.mark.parametrize(
    "environment,profile",
    [("production", "production"), ("production", "lean"), ("demo", "production")],
)
def test_production_refuses_direct_smoke_only_promotion(tmp_path, environment, profile):
    script = f"ENVIRONMENT={environment} COST_PROFILE={profile}\n" + """
VERIFIED_REVISION=assistant-001
candidate_target() { echo "assistant-001 https://candidate---app.run.app"; }
gcloud() { echo "$*"; }
promote
"""
    result = run_functions(tmp_path, script)
    assert result.returncode != 0 and "requires evidence" in result.stderr
    assert "update-traffic" not in result.stdout


@pytest.mark.parametrize("baseline", ["absent", "empty", "split", "ready"])
def test_no_first_traffic_without_a_ready_production_baseline(tmp_path, baseline):
    script = f"baseline={baseline}\n" + """
ASSISTANT_SERVICE_NAME=assistant REGION=region PROJECT_ID=test PYTHON_BIN="$TEST_PYTHON"
gcloud() {
  if [[ "$baseline" == absent ]]; then return 1; fi
  if [[ "$baseline" == ready ]]; then
    echo '{"status":{"traffic":[{"revisionName":"assistant-001","percent":100}]}}'
  elif [[ "$baseline" == split ]]; then
    echo '{"status":{"traffic":[{"revisionName":"assistant-001","percent":90},
                               {"revisionName":"assistant-002","percent":10}]}}'
  else
    echo '{"status":{"traffic":[]}}'
  fi
}
require_assistant_baseline
"""
    result = run_functions(tmp_path, script)
    assert (result.returncode == 0) == (baseline == "ready"), result.stderr


@pytest.mark.parametrize(
    "operation,allowed",
    [
        ("promote assistant-002", True),
        ("promote assistant-003", False),
        ("rollback assistant-001", True),
        ("rollback assistant-002", False),
        ("rollback assistant-003", False),
    ],
)
def test_production_only_rolls_back_to_the_tagged_baseline(tmp_path, operation, allowed):
    script = """
ENVIRONMENT=production COST_PROFILE=production VERIFIED_REVISION=assistant-002
ASSISTANT_SERVICE_NAME=assistant REGION=region PROJECT_ID=test PYTHON_BIN="$TEST_PYTHON"
candidate_target() { echo "assistant-002 https://candidate---app.run.app"; }
gcloud() {
  if [[ "$*" == *"services describe"* ]]; then
    echo '{"status":{"traffic":[{"revisionName":"assistant-001","percent":100,"tag":"rollback"},
                               {"revisionName":"assistant-002","tag":"candidate"}]}}'
  else
    echo "$*"
  fi
}
""" + operation + "\n"
    result = run_functions(tmp_path, script)
    assert (result.returncode == 0) == allowed, result.stderr
    assert ("update-traffic" in result.stdout) == allowed
    if allowed and operation.startswith("promote"):
        assert "--update-tags=rollback=assistant-001" in result.stdout
        assert "--to-revisions=assistant-002=100" in result.stdout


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
  DISPATCH_TOOLBOX_IMAGE=registry/toolbox-dispatch:commit-a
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
    manifest = (tmp_path / "release-manifest.txt").read_text().splitlines()
    assert len(manifest) == 5 and manifest[-1].startswith("registry/toolbox-dispatch@sha256:")
    check = """
PROJECT_ID=test
RELEASE_FILE=release-manifest.txt
BUILD_TAG=commit-a
ASSISTANT_IMAGE=registry/app:commit-a
TOOLBOX_IMAGE=registry/toolbox:commit-a
MIGRATION_IMAGE=registry/migrate:commit-a
DISPATCH_TOOLBOX_IMAGE=registry/toolbox-dispatch:commit-a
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
