"""Run CI guards with synthetic Git, time and scanner inputs, without a runner."""

import os
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOW = yaml.safe_load(Path(".github/workflows/ci.yml").read_text(encoding="utf-8"))
STEPS = WORKFLOW["jobs"]["test"]["steps"]
AUTH, CHECKOUT, SOURCE, SCAN = STEPS[:4]
DEADLINES = [s for s in STEPS if s.get("name", "").startswith("Check manual CI deadline")]
COMMIT = "c" * 40
TREE = "d" * 40
MANUAL = {
    "GITHUB_REPOSITORY": "PiyushJayant/pacetrellis",
    "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/main",
    "GITHUB_RUN_NUMBER": "12", "REVIEWED_NUMBER": "12", "GITHUB_RUN_ATTEMPT": "1",
    "GITHUB_ACTOR": "operator", "TRIGGERING_ACTOR": "operator", "REVIEWED_ACTOR": "operator",
    "GITHUB_SHA": COMMIT, "EXPECTED_COMMIT": COMMIT, "REVIEWED_COMMIT": COMMIT,
    "WORKFLOW_SHA": COMMIT, "REVIEWED_TREE": TREE, "CHECKED": COMMIT, "CHECKED_TREE": TREE,
    "REVIEWED_START": "1800000000", "REVIEWED_END": "1800086400", "NOW": "1800000000",
}
DOUBLES = r"""
date() { printf '%s\n' "$NOW"; }
git() {
  [[ "${FAULT:-}" != "$1" ]] || return 79
  case "$*" in
    "rev-parse --verify HEAD") echo "$CHECKED" ;;
    "rev-parse --verify HEAD^{tree}") echo "$CHECKED_TREE" ;;
    "status --porcelain --untracked-files=all") printf '%s' "${CHANGES:-}" ;;
    *) return 81 ;;
  esac
}
id() {
  case "$1" in
    -u) echo 1001 ;;
    -g) echo 1002 ;;
    *) return 81 ;;
  esac
}
docker() {
  printf '%s\n' "$*"
  [[ -z "${FAIL_SCAN:-}" || " $* " != *" $FAIL_SCAN "* ]]
}
"""


def run(tmp_path, step, **overrides):
    env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "TEMP") if k in os.environ}
    bash = Path(os.environ["ProgramFiles"]) / "Git/bin/bash.exe" if os.name == "nt" else "bash"
    return subprocess.run(
        [bash, "--noprofile", "--norc", "-s"], cwd=tmp_path,
        input=DOUBLES + step["run"], text=True, capture_output=True, timeout=20,
        env={**env, **MANUAL, **overrides},
    )


def test_manual_ci_runs_the_required_job_and_publishes_evidence_last():
    events = WORKFLOW.get("on", WORKFLOW.get(True))
    assert set(events) == {"push", "pull_request", "workflow_dispatch"}
    fields = events["workflow_dispatch"]["inputs"]
    assert set(fields) == {"expected_commit"}
    assert fields["expected_commit"]["required"] and fields["expected_commit"]["type"] == "string"
    assert WORKFLOW["permissions"] == {"contents": "read"}
    assert "secrets." not in str(WORKFLOW) and "github.token" not in str(WORKFLOW)
    assert AUTH["env"] == {
        "EXPECTED_COMMIT": "${{ inputs.expected_commit }}",
        "REVIEWED_ACTOR": "${{ vars.CI_REVIEWED_ACTOR }}",
        "REVIEWED_NUMBER": "${{ vars.CI_REVIEWED_RUN_NUMBER }}",
        "REVIEWED_COMMIT": "${{ vars.CI_REVIEWED_COMMIT }}",
        "REVIEWED_TREE": "${{ vars.CI_REVIEWED_TREE }}",
        "REVIEWED_START": "${{ vars.CI_REVIEWED_START_EPOCH }}",
        "REVIEWED_END": "${{ vars.CI_REVIEWED_END_EPOCH }}",
        "WORKFLOW_SHA": "${{ github.workflow_sha }}",
        "TRIGGERING_ACTOR": "${{ github.triggering_actor }}",
    }
    assert CHECKOUT["uses"].startswith("actions/checkout@")
    assert CHECKOUT["with"] == {"fetch-depth": 0, "persist-credentials": False}
    assert SOURCE["env"] == {"REVIEWED_TREE": AUTH["env"]["REVIEWED_TREE"]}
    builds = [i for i, s in enumerate(STEPS) if s.get("run", "").startswith("docker build ")]
    first, last = DEADLINES
    assert STEPS.index(first) < min(builds) < max(builds) < STEPS.index(last)
    assert first["env"] == last["env"] == {"REVIEWED_END": AUTH["env"]["REVIEWED_END"]}
    assert STEPS[-2] == last and STEPS[-1]["uses"].startswith("actions/upload-artifact@")


@pytest.mark.parametrize("event", ["push", "pull_request", "workflow_dispatch"])
def test_ci_accepts_expected_events_and_verifies_source(tmp_path, event):
    args = {"GITHUB_EVENT_NAME": event}
    if event != "workflow_dispatch":
        args.update({k: "" for k in MANUAL if k.startswith(("REVIEWED_", "EXPECTED_"))})
    for step in (AUTH, SOURCE, *DEADLINES):
        result = run(tmp_path, step, **args)
        assert result.returncode == 0, result.stderr
        if step == SOURCE:
            assert COMMIT in result.stdout and TREE in result.stdout


@pytest.mark.parametrize(("key", "value"), [
    ("GITHUB_EVENT_NAME", "other"), ("GITHUB_REPOSITORY", "other/project"),
    ("GITHUB_REF", "refs/heads/other"),
    ("GITHUB_REF", "refs/tags/rc-c66c3e8"), ("GITHUB_RUN_ATTEMPT", "2"),
    ("GITHUB_RUN_NUMBER", "13"), ("REVIEWED_NUMBER", ""), ("REVIEWED_ACTOR", ""),
    ("GITHUB_ACTOR", "someone-else"), ("TRIGGERING_ACTOR", "someone-else"),
    ("EXPECTED_COMMIT", COMMIT[:7]), ("GITHUB_SHA", TREE), ("WORKFLOW_SHA", TREE),
    ("REVIEWED_COMMIT", ""), ("REVIEWED_TREE", "x" * 40), ("REVIEWED_START", "1+1"),
    ("REVIEWED_START", "1800000001"), ("REVIEWED_END", "1800000000"),
    ("REVIEWED_END", "1800086401"), ("REVIEWED_END", ""),
])
def test_manual_ci_requires_one_authorized_run(tmp_path, key, value):
    assert run(tmp_path, AUTH, **{key: value}).returncode != 0


@pytest.mark.parametrize(("key", "value"), [
    ("CHECKED", TREE), ("CHECKED_TREE", COMMIT), ("CHANGES", "?? extra"),
    ("FAULT", "rev-parse"), ("FAULT", "status"),
])
def test_manual_ci_rejects_drift_or_failed_git(tmp_path, key, value):
    assert run(tmp_path, SOURCE, **{key: value}).returncode != 0


def test_manual_ci_rechecks_expiry_before_builds_and_publication(tmp_path):
    for step in DEADLINES:
        assert run(tmp_path, step, NOW=MANUAL["REVIEWED_END"]).returncode != 0
        assert run(tmp_path, step, REVIEWED_END="").returncode != 0


def test_scanner_covers_checkout_and_history_and_propagates_failures(tmp_path):
    result = run(tmp_path, SCAN, GITHUB_WORKSPACE="/example")
    assert result.returncode == 0, result.stderr
    history, files = result.stdout.splitlines()
    for line in (history, files):
        assert "--network=none --read-only" in line and "--volume=/example:/repo:ro" in line
        assert "--user=1001:1002" in line
        assert "gitleaks:v8.24.2" in line and "--redact" in line
    assert " git --log-opts=--all HEAD " in history and " dir " in files
    for method in ("git", "dir"):
        assert run(tmp_path, SCAN, GITHUB_WORKSPACE="/example", FAIL_SCAN=method).returncode != 0
