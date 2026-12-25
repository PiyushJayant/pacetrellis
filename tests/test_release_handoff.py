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

from pacetrellis.tokenization import subject_token, tenant_token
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
    assert "TAXONOMY_VERSION=" not in app
    assert "BIGQUERY_CONNECTION_ID=" not in app
    full = deploy.split("  full)")[1].split("    ;;")[0]
    assert full.index("provision.sh") < full.index("identity_setup.py") < full.index("build_images")
    assert full.index("verify_candidate") < full.index("monitoring.sh") < full.index("promote")
    assert "if is_private_release_profile; then" in full
    assert "else\n      promote\n    fi" in full
    assert "verify) verify_candidate ;;" in deploy


def test_approved_cloud_workflow_installs_dependencies_and_transfers_manifest():
    workflow = yaml.safe_load(Path(".github/workflows/cloud-validation.yml").read_text())
    steps = workflow["jobs"]["approved-cloud-change"]["steps"]
    commands = [step.get("run", "") for step in steps]
    install = next(i for i, cmd in enumerate(commands) if "requirements-setup.txt" in cmd)
    execute = next(i for i, cmd in enumerate(commands) if "bash setup/cloud_operations.sh" in cmd)
    download = next(i for i, s in enumerate(steps) if "download-artifact" in s.get("uses", ""))
    upload = next(i for i, s in enumerate(steps) if "upload-artifact" in s.get("uses", ""))
    assert install < download < execute < upload
    assert steps[download]["with"]["name"] == steps[upload]["with"]["name"]
    assert "github.sha" in steps[upload]["with"]["name"]
    assert "inputs.build_run_id" in steps[download]["with"]["run-id"]
    for action in ("verify", "promote", "runtime-probe", "runtime-promote"):
        assert f'"{action}"' in steps[download]["if"]
    assert steps[download - 1]["if"] == steps[download]["if"] == steps[download + 1]["if"]
    assert "secrets.SMOKE_ID_TOKEN" in steps[execute]["env"]["SMOKE_ID_TOKEN"]
    assert "SMOKE_ID_TOKEN" not in commands[execute]
    assert "inputs.action != 'runtime-promote'" in steps[execute]["if"]
    assert "inputs.action != 'runtime-probe'" in steps[execute]["if"]
    provenance = commands[download - 1]
    for check in (
        ".head_sha == $sha", ".head_repository.full_name == $repo", ".id | tostring",
        '.conclusion == "success"', '.event == "workflow_dispatch"', '.status == "completed"',
        '.path == ".github/workflows/cloud-validation.yml"',
        "Cloud validation build at ", "Cloud validation full at ",
    ):
        assert check in provenance
    assert workflow["run-name"] == "Cloud validation ${{ inputs.action }} at ${{ github.sha }}"
    assert "inputs.action == 'build' || inputs.action == 'full'" == steps[upload]["if"]


def run_functions(tmp_path, script):
    bash = shutil.which("bash")
    if os.name == "nt":
        bash = shutil.which(str(Path(os.environ["ProgramFiles"]) / "Git/bin/bash.exe"))
    if not bash:
        pytest.skip("Bash is required for deployment function tests")
    deploy = Path("setup/deploy.sh").read_text(encoding="utf-8")
    functions = deploy[
        deploy.index("is_private_release_profile() {"):
        deploy.index('if [[ "${ACTION}" == "promote"')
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
        env={**os.environ, "TMPDIR": tmp_path.as_posix(),
             "SCRIPT_DIR": (Path.cwd() / "setup").as_posix(),
             "TEST_PYTHON": Path(sys.executable).as_posix()},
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


@pytest.mark.parametrize("response", ["return 1", "echo DOCKER; return 1", "echo MAVEN", "echo"])
def test_build_refuses_unverified_repository_before_submission(tmp_path, response):
    result = run_functions(tmp_path, r"""
PROJECT_ID=test REGION=us-central1 AR_REPO=images
git() { : >unexpected; return 82; }
gcloud() {
  [[ "$1 $2 $3" == "artifacts repositories describe" ]] || { : >unexpected; return 81; }
  """ + response + """
}
build_images
""")
    assert result.returncode and "repository" in result.stderr
    assert not (tmp_path / "unexpected").exists()
    assert not (tmp_path / "release-manifest.txt").exists()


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
REPO_ROOT="$PWD" PROJECT_ID=test SKIP_EXISTING_IMAGES=false REGION=us-central1 AR_REPO=images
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
  if [[ "$1 $2 $3" == "artifacts repositories describe" ]]; then
    [[ "$4" == images && "$*" == *"--location=us-central1"* && "$*" == *"--project=test"* ]]
    : >checked-repository
    echo DOCKER
  elif [[ "$1" == builds ]]; then
    [[ -e checked-repository ]]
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
    wrapper = Path("setup/cloud_operations.sh").read_text(encoding="utf-8")
    # Omit the common.sh import. Billing checks and the deploy entry point are stubs.
    script = f"set -- {action}\n" + """
SCRIPT_DIR=fixture
PROJECT_ID=test ENABLE_BILLABLE_OPERATIONS=true BILLING_ACK=I_ACKNOWLEDGE_GCP_CHARGES
export SMOKE_ID_TOKEN=synthetic ASSISTANT_INVOKER_TOKEN=private
verify_operation() { :; }
require_command() { :; }
validate_config() { :; }
gcloud() {
  if printenv SMOKE_ID_TOKEN >/dev/null; then return 42; fi
  if printenv ASSISTANT_INVOKER_TOKEN >/dev/null; then return 42; fi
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
    [("production", "production"), ("production", "lean"), ("demo", "production"),
     ("staging", "staging")],
)
def test_private_profile_refuses_direct_smoke_only_promotion(tmp_path, environment, profile):
    script = f"ENVIRONMENT={environment} COST_PROFILE={profile}\n" + """
VERIFIED_REVISION=assistant-001
candidate_target() { echo "assistant-001 https://candidate---app.run.app"; }
gcloud() { echo "$*"; }
promote
"""
    result = run_functions(tmp_path, script)
    assert result.returncode != 0 and "requires evidence" in result.stderr
    assert "update-traffic" not in result.stdout


@pytest.mark.parametrize("baseline", ["absent", "empty", "split", "public", "drift", "ready"])
def test_no_first_traffic_without_a_ready_production_baseline(tmp_path, baseline):
    script = f"baseline={baseline}\n" + """
ASSISTANT_SERVICE_NAME=assistant REGION=region PROJECT_ID=test PYTHON_BIN="$TEST_PYTHON"
gcloud() {
  if [[ "$baseline" == absent ]]; then return 1; fi
  if [[ "$*" == *get-iam-policy* ]]; then
    if [[ "$baseline" == public ]]; then
      echo '{"bindings":[{"role":"roles/run.invoker","members":["allUsers"]}]}'
    else echo '{"bindings":[]}'; fi
    return
  fi
  if [[ "$baseline" == ready || "$baseline" == public || "$baseline" == drift ]]; then
    echo '{"metadata":{"name":"assistant","generation":3},
      "status":{"observedGeneration":3,"conditions":[{"type":"Ready","status":"True"}],
      "traffic":[{"revisionName":"assistant-001","percent":100}]}}'
  elif [[ "$baseline" == split ]]; then
    echo '{"metadata":{"name":"assistant","generation":3},
      "status":{"observedGeneration":3,"conditions":[{"type":"Ready","status":"True"}],
      "traffic":[{"revisionName":"assistant-001","percent":90},
                               {"revisionName":"assistant-002","percent":10}]}}'
  else
    echo '{"status":{"traffic":[]}}'
  fi
}
if [[ "$baseline" == drift ]]; then ASSISTANT_BASELINE=assistant-000; fi
require_assistant_baseline
"""
    result = run_functions(tmp_path, script)
    assert (result.returncode == 0) == (baseline == "ready"), result.stderr


@pytest.mark.parametrize(
    "operation,allowed",
    [
        ("promote assistant-002", False),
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
    echo '{"metadata":{"name":"assistant","generation":3},
      "status":{"observedGeneration":3,"conditions":[{"type":"Ready","status":"True"}],
      "traffic":[{"revisionName":"assistant-001","percent":100,"tag":"rollback"},
                               {"revisionName":"assistant-002","tag":"candidate"}]}}'
  else
    echo "$*"
  fi
}
""" + operation + "\n"
    result = run_functions(tmp_path, script)
    assert (result.returncode == 0) == allowed, result.stderr
    assert ("update-traffic" in result.stdout) == allowed


@pytest.mark.parametrize("result", ["recovered", "stale", "unready", "wrong_split", "failed"])
def test_rollback_requires_verified_readback(tmp_path, result):
    script = "result=" + result + "\n" + r"""
ENVIRONMENT=production COST_PROFILE=production
ASSISTANT_SERVICE_NAME=assistant REGION=region PROJECT_ID=test PYTHON_BIN="$TEST_PYTHON"
gcloud() {
  if [[ "$*" == *"services update-traffic"* ]]; then
    echo wrote >>changes
    [[ "$result" != failed ]]
  else
    local generation=5 observed=5 ready=False baseline=5
    if [[ -e changes ]]; then
      generation=6
      if [[ "$result" != stale ]]; then observed=6; fi
      if [[ "$result" != unready ]]; then ready=True; fi
      if [[ "$result" != wrong_split ]]; then baseline=100; fi
    fi
    printf '{"metadata":{"name":"assistant","generation":%d},' "$generation"
    printf '"status":{"observedGeneration":%d,"conditions":[{"type":"Ready","status":"%s"}],' \
      "$observed" "$ready"
    printf '"traffic":[{"revisionName":"assistant-001","percent":%d,"tag":"rollback"},' "$baseline"
    printf '{"revisionName":"assistant-002","percent":%d,"tag":"candidate"}]}}' "$((100-baseline))"
  fi
}
rollback assistant-001
"""
    run = run_functions(tmp_path, script)
    assert (run.returncode == 0) == (result == "recovered"), run.stderr
    assert (tmp_path / "changes").read_text().splitlines() == ["wrote"]
    if result not in {"failed", "recovered"}:
        assert "Rollback outcome uncertain" in run.stderr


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
    path = tmp_path / "release-manifest.txt"
    original = path.read_bytes()
    exact = check.replace("d\\n' 2", "d\\n' 1")
    assert run_functions(tmp_path, exact).returncode == 0
    for altered in (original.rstrip(b"\n"), original + b"\n", original + b"\x00"):
        path.write_bytes(altered)
        assert "does not match" in run_functions(tmp_path, exact).stderr
    path.unlink()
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
    import json

    calls = []

    def request(endpoint, *, method, token, payload=None):
        assert token == "synthetic"
        calls.append((method, endpoint))
        if endpoint.endswith("/run"):
            assert payload["userId"] == "owner"
            assert "smoke-test-value" not in str(payload)
            name = "search_notes_semantic" if marker else "get_pacetrellis_trends"
            result = (
                [{"id": 42, "title": f"{marker} launch note"}] if marker
                else {"scope": "own_activity", "rows": []}
            )
            text = "### Notes\nsmoke-test-value" if marker else "### Activity analytics"
            return [
                {"content": {"role": "model", "parts": [{"functionCall": {"name": name}}]}},
                {"content": {"role": "user", "parts": [{"functionResponse": {
                    "name": name, "response": {"result": json.dumps(result)},
                }}]}},
                {"content": {"role": "model", "parts": [{"text": text}]}},
            ]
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


@pytest.mark.parametrize("scenario", [
    "ok", "invalid", "drift", "smoke_failure", "changed", "failed_update",
    "failed_postcheck", "demo", "lean", "legacy",
])
@pytest.mark.parametrize("percent", [5, 25, 100])
def test_runtime_promotion_checks_evidence_before_smoke_and_traffic(tmp_path, scenario, percent):
    command = "runtime_promote . 22 " + str(percent)
    if scenario == "legacy":
        command = "runtime_promote probe.json restore.json"
    script = f"scenario={scenario}\n" + """
AUTH_MODE=identity_platform APP_MODE=full SMOKE_ID_TOKEN=fixture
ENVIRONMENT=production COST_PROFILE=production
if [[ "$scenario" == demo ]]; then AUTH_MODE=disabled; fi
if [[ "$scenario" == lean ]]; then COST_PROFILE=lean; fi
BUILD_TAG=approved REPO_ROOT="$PWD" PYTHON_BIN=offline_gate
ASSISTANT_SERVICE_NAME=app PROJECT_ID=test-project REGION=us-central1
candidate_target() { echo "app-001 https://candidate---app.run.app"; }
offline_gate() {
  [[ "$*" == "-P -m setup.rollout_stage_gate --bundle . --run-id 22 --percent "* ]]
  [[ "$*" == *"--commit approved --revision app-001"* ]]
  if [[ "${!#}" == --post ]]; then
    echo post >> steps
    [[ "$scenario" != failed_postcheck ]] || return 1
  else
    echo gate >> steps
    [[ "$scenario" != invalid ]] || return 1
    if [[ "$scenario" == changed && -f smoke ]]; then return 1; fi
  fi
  echo app-000
}
verify_candidate() {
  echo smoke >> steps
  touch smoke
  VERIFIED_REVISION=app-001
  if [[ "$scenario" == drift ]]; then VERIFIED_REVISION=app-002; fi
  [[ "$scenario" != smoke_failure ]]
}
gcloud() {
  [[ "$*" == "run services update-traffic app "* ]] || return 1
  echo traffic >> steps
  echo "$*"
  [[ "$scenario" != failed_update ]]
}
""" + command + "\n"
    result = run_functions(tmp_path, script)
    assert (result.returncode == 0) == (scenario == "ok"), result.stderr
    expected = {
        "invalid": ["gate"], "drift": ["gate", "smoke"],
        "smoke_failure": ["gate", "smoke"], "changed": ["gate", "smoke", "gate"],
        "demo": [], "lean": [], "legacy": [],
        "failed_update": ["gate", "smoke", "gate", "traffic"],
    }.get(scenario, ["gate", "smoke", "gate", "traffic", "post"])
    log = tmp_path / "steps"
    assert (log.read_text().splitlines() if log.exists() else []) == expected
    if "traffic" in expected:
        split = f"app-001={percent}"
        if percent < 100:
            split += f",app-000={100 - percent}"
        assert "--update-tags=rollback=app-000" in result.stdout
        assert "--to-revisions=" + split == result.stdout.splitlines()[0].split()[-1]


@pytest.mark.parametrize("anonymous", ["403", "200", "000"])
def test_production_verify_candidate_uses_serverless_invoker_header(tmp_path, anonymous):
    script = f"anonymous={anonymous}\n" + r"""
ENVIRONMENT=production COST_PROFILE=production
PROJECT_ID=test REGION=region ASSISTANT_SERVICE_NAME=assistant ASSISTANT_SA=app-sa
APP_MODE=full AUTH_MODE=identity_platform SMOKE_ID_TOKEN=synthetic-user-token
BIGQUERY_DATASET=test BIGQUERY_CONNECTION_ID=test DEFAULT_TIMEZONE=UTC
IDENTITY_PLATFORM_PROJECT_ID=test BOOTSTRAP_IDP_SUBJECT=test DEFAULT_TENANT_ID=test
DEMO_SUBJECT_ID=test TOOLBOX_SERVICE_NAME=toolbox SCRIPT_DIR=stub PYTHON_BIN=python_stub
ASSISTANT_IMAGE="registry/app@sha256:$(printf '%064d' 1)"
gcloud() {
  if [[ "$*" == "run services describe assistant "* && "$*" == *"--format=json" ]]; then
    printf '{"status":{"traffic":[{"tag":"candidate","revisionName":"assistant-001",'
    printf '"url":"https://candidate---assistant.example.run.app"}]}}'
  elif [[ "$*" == "run revisions describe "* ]]; then
    echo "$ASSISTANT_IMAGE"
  elif [[ "$*" == "auth print-identity-token --impersonate-service-account="* ]]; then
    echo synthetic-toolbox-token
  elif [[ "$*" == "run services describe assistant "* && "$*" == *"value(status.url)" ]]; then
    echo https://assistant.example.run.app
  elif [[ "$*" == "auth print-identity-token --audiences=https://assistant.example.run.app" ]]; then
    echo synthetic-invoker-token
  else echo https://toolbox.run.app
  fi
}
curl() {
  [[ "$*" != *"synthetic-toolbox-token"* && "$*" != *"synthetic-invoker-token"* ]] || exit 88
  if [[ "$*" == *"readyz"* ]]; then
    header="$(cat)"
    [[ "$header" == "X-Serverless-Authorization: Bearer synthetic-invoker-token" ]] || exit 89
    echo '{"ready":true,"loaded_agents":[
      "task_agent","analytics_agent","notes_agent","calendar_agent"]}'
  elif [[ "$*" == *"healthz"* ]]; then
    header="$(cat)"
    [[ "$header" == "X-Serverless-Authorization: Bearer synthetic-invoker-token" ]] || exit 90
    echo 404
  elif [[ "$*" == *"/health"* && "$*" != *"-H @-"* ]]; then
    echo "$anonymous"
  elif [[ "$*" == *"/health"* ]]; then
    header="$(cat)"
    [[ "$header" == "X-Serverless-Authorization: Bearer synthetic-invoker-token" ]] || exit 91
  elif [[ "$*" == *"-H @-"* ]]; then
    cat >/dev/null
  else echo 403
  fi
}
python_stub() {
  if [[ "$1" == stub/smoke_test.py ]]; then
    [[ "$*" != *"synthetic-user-token"* && "$*" != *"synthetic-invoker-token"* ]]
    [[ "${ASSISTANT_INVOKER_TOKEN:-}" == "synthetic-invoker-token" ]]
    [[ "$*" == *"--assistant-url=https://candidate---assistant.example.run.app"* ]]
  else "$TEST_PYTHON" "$@"
  fi
}
verify_candidate
[[ -z "${assistant_invoker_token:-}" ]]
"""
    result = run_functions(tmp_path, script)
    if anonymous != "403":
        assert result.returncode and "did not deny anonymous" in result.stderr
        return
    assert result.returncode == 0, result.stderr
    assert "synthetic-invoker-token" not in result.stdout + result.stderr
    assert "synthetic-user-token" not in result.stdout + result.stderr
    assert "[OK] Candidate verified: assistant-001" in result.stdout


def test_smoke_dual_headers_and_invoker_token_validation(monkeypatch):
    seen = []

    class FakeResponse:
        def __init__(self, url, body):
            self._url = url
            self._body = body

        def geturl(self):
            return self._url

        def read(self):
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    def fake_urlopen(request, timeout=300):
        headers = {k.lower(): v for k, v in request.header_items()}
        seen.append((request.full_url, headers))
        if request.full_url.endswith("/auth/me") and "authorization" not in headers:
            raise urllib.error.HTTPError(request.full_url, 401, "unauthorized", {}, None)
        return FakeResponse(request.full_url, b'{"tenant_id":"t","subject_id":"u"}')

    monkeypatch.setattr(smoke_test.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setenv("SMOKE_ID_TOKEN", "user-jwt")
    monkeypatch.setenv("ASSISTANT_INVOKER_TOKEN", "invoker-jwt")
    invoker = smoke_test.pop_invoker_token()
    assert invoker == "invoker-jwt" and "ASSISTANT_INVOKER_TOKEN" not in os.environ
    token = smoke_test.verify_smoke_identity(
        "https://candidate.run.app", {"tenant_id": "t", "subject_id": "u"}, invoker_token=invoker
    )
    assert token == "user-jwt"
    assert seen[0][1]["x-serverless-authorization"] == "Bearer invoker-jwt"
    assert "authorization" not in seen[0][1]
    assert seen[1][1]["x-serverless-authorization"] == "Bearer invoker-jwt"
    assert seen[1][1]["authorization"] == "Bearer user-jwt"
    monkeypatch.setenv("ASSISTANT_INVOKER_TOKEN", "bad token")
    with pytest.raises(ValueError, match="ASSISTANT_INVOKER_TOKEN"):
        smoke_test.pop_invoker_token()


def test_production_deploy_and_provision_require_and_bind_web_key_secret():
    deploy = Path("setup/deploy.sh").read_text(encoding="utf-8")
    app = deploy.split("deploy_assistant() {")[1].split("setup_analytics() {")[0]
    assert 'is_private_release_profile && [[ "${AUTH_MODE}" == "identity_platform"' in app
    assert '-z "${IDENTITY_PLATFORM_WEB_API_KEY_SECRET:-}"' in app
    provision = Path("setup/provision.sh").read_text(encoding="utf-8")
    assert 'gcloud secrets add-iam-policy-binding "${IDENTITY_PLATFORM_WEB_API_KEY_SECRET}"' in (
        provision
    )
    common = Path("setup/common.sh").read_text(encoding="utf-8")
    assert (
        "staging and production full mode require IDENTITY_PLATFORM_WEB_API_KEY_SECRET"
        in common
    )


def test_common_validate_config_enforces_web_key_secret(tmp_path):
    bash = shutil.which("bash")
    if os.name == "nt":
        bash = shutil.which(str(Path(os.environ["ProgramFiles"]) / "Git/bin/bash.exe"))
    if not bash:
        pytest.skip("Bash is required for common.sh tests")
    common = Path("setup/common.sh").read_text(encoding="utf-8")
    helpers = common[common.index("require_boolean() {"):common.index("preflight() {")]
    base_vars = {
        "PROJECT_ID": "test-project", "REGION": "us-central1", "ALLOYDB_REGION": "us-central1",
        "APP_MODE": "full", "ANALYTICS_BACKEND": "federated", "AUTH_MODE": "identity_platform",
        "ENABLE_DATASTREAM": "false",
        "ANALYTICS_MAX_RANGE_DAYS": "90", "ANALYTICS_QUERY_TIMEOUT_SECONDS": "30",
        "ANALYTICS_MAX_BYTES_BILLED": "1073741824", "TAXONOMY_VERSION": "taxonomy_v1",
        "ENVIRONMENT": "production", "COST_PROFILE": "production",
        "DEFAULT_TENANT_ID": "11111111-1111-4111-8111-111111111111",
        "DEMO_SUBJECT_ID": "22222222-2222-4222-8222-222222222222",
        "LOAD_TEST_TENANT_ID": "11111111-1111-4111-8111-111111111111",
        "LOAD_TEST_SUBJECT_ID": "22222222-2222-4222-8222-222222222222",
        "ALLOYDB_CLUSTER": "cluster", "DR_RESTORE_CLUSTER": "cluster-dr-restore",
        "DR_RESTORE_INSTANCE": "dr-primary", "LOAD_TEST_P95_LIMIT_SECONDS": "5",
        "LOAD_TEST_P99_LIMIT_SECONDS": "10", "LOAD_TEST_MAX_ERROR_RATE_PERCENT": "1",
        "LOAD_TEST_FIXTURE_EVENTS": "1000000", "BOOTSTRAP_IDP_SUBJECT": "real-uid",
        "IDENTITY_PLATFORM_WEB_API_KEY_SECRET": "",
        "ENABLE_IDENTITY_CONTROLLED_REGISTRATION": "true",
        "IDENTITY_BEFORE_CREATE_URL": "https://example.invalid/before-create",
        "IDENTITY_PASSWORD_MIN_LENGTH": "12", "IDENTITY_PASSWORD_MAX_LENGTH": "128",
        "PYTHON_BIN": Path(sys.executable).as_posix(),
    }
    cases = [
        ({"IDENTITY_PLATFORM_WEB_API_KEY_SECRET": ""}, "IDENTITY_PLATFORM_WEB_API_KEY_SECRET"),
        (
            {"IDENTITY_PLATFORM_WEB_API_KEY_SECRET": "bad/secret"},
            "IDENTITY_PLATFORM_WEB_API_KEY_SECRET",
        ),
    ]
    for overrides, expected in cases:
        assignments = "\n".join(f'export {k}="{v}"' for k, v in {**base_vars, **overrides}.items())
        script = f"set -euo pipefail\n{assignments}\n{helpers}\nvalidate_config\n"
        result = subprocess.run(
            [bash, "--noprofile", "--norc", "-s"], input=script, cwd=tmp_path,
            text=True, capture_output=True, timeout=15,
        )
        assert result.returncode != 0 and expected in result.stderr, (overrides, result.stderr)
