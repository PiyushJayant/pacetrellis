"""Synthetic staging decisions only. Never use a deployment file or provider tools."""

import hashlib
import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from setup import cloud_guard as guard
from setup import maintainer as sole


def digest(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def staging(tmp_path, monkeypatch):
    for key in [*guard.OPTIONAL_KEYS, "CLOUD_OPERATION_TARGET", "GITHUB_ACTIONS"]:
        monkeypatch.delenv(key, raising=False)
    env = {
        **dict.fromkeys(guard.RESOURCE_KEYS, "fixture"),
        **guard.BILLING_GATES,
        "GOOGLE_CLOUD_PROJECT": "test-stage",
        "STAGING_PROJECT": "test-stage",
        "PRODUCTION_PROJECT": "test-prod",
        "ENVIRONMENT": "staging",
        "COST_PROFILE": "staging",
        "APP_MODE": "full",
        "AUTH_MODE": "identity_platform",
        "ANALYTICS_BACKEND": "federated",
        "ENABLE_DATASTREAM": "false",
        "BUDGET_AMOUNT": "10USD",
        "CLOUD_APPROVED_ACTION": "preflight",
        "CLOUD_APPROVED_PROJECT": "test-stage",
    }
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    (tmp_path / ".env").write_bytes(b"fixture")
    monkeypatch.setattr(guard, "ROOT", tmp_path)
    monkeypatch.setattr(guard, "_release", lambda: "a" * 40)
    monkeypatch.setattr(guard, "_operator", lambda: "operator")
    monkeypatch.setattr(sole, "execution_host", lambda: "linux:test")
    monkeypatch.setattr(sole, "require_active", lambda _: None)
    now = datetime.now(UTC)
    request = dict(
        schema=sole.REQUEST, operator="operator", action="preflight", target="",
        config_sha256=digest(b"fixture"), resources=guard._resources("preflight"),
        release="a" * 40, host="linux:test",
        rollback_target="prior", cleanup_owner="operator", cleanup_authority="operator",
        billing_disablement_owner="operator", currency="USD",
        spend_cap_minor=500, stop_at_minor=400,
        exposure=dict(accrued_minor=100, pending_minor=50, estimate_minor=249, reserve_minor=100),
        observed_at=(now - timedelta(minutes=4)).isoformat(),
        prepared_at=(now - timedelta(minutes=3)).isoformat(),
        cutoff_at=(now + timedelta(minutes=20)).isoformat(),
        expires_at=(now + timedelta(minutes=30)).isoformat(),
    )
    approval = dict(
        schema=sole.SCHEMA, approver="operator", decision=sole.DECISION,
        issued_at=(now - timedelta(minutes=1)).isoformat(),
        evidence={k: digest(k.encode()) for k in (
            "window", "owner", "finops", "offline", "billing", "recovery",
        )},
    )

    def install():
        data = json.dumps(request).encode()
        approval["request_sha256"] = digest(data)
        final = json.dumps(approval).encode()
        documents = {digest(final): final, digest(data): data}
        monkeypatch.setenv("CLOUD_APPROVAL_SHA256", digest(final))
        monkeypatch.setattr(guard, "_reviewed_bytes", documents.__getitem__)
        return documents

    install()
    return SimpleNamespace(
        request=request, approval=approval, install=install, now=now, root=tmp_path,
    )


def test_authorization_is_later_than_exact_proposal_and_matches_active_run(staging, monkeypatch):
    guard.require_cloud_approval("test-stage", "preflight")
    monkeypatch.setattr(sole, "require_active", lambda _: pytest.fail("consumed during review"))
    monkeypatch.setattr(sole, "preflight", lambda *_: None)
    guard.verify_operation("preflight", preflight=True)

    def deny(_):
        raise ValueError()

    monkeypatch.setattr(sole, "require_active", deny)
    with pytest.raises(RuntimeError):
        guard.require_cloud_approval("test-stage", "preflight")


@pytest.mark.parametrize("section,field,value", [
    ("request", "operator", "other"), ("request", "host", "linux:elsewhere"),
    ("request", "schema", "operation/v1"), ("request", "extra", 1),
    ("request", "target", "revision"), ("request", "release", "b" * 40),
    ("request", "resources", {}), ("request", "config_sha256", "0" * 64),
    ("request", "currency", "INR"), ("request", "action", "full"),
    ("request", "reviewer", "alias"), ("request", "spend_cap_minor", 499),
    ("request", "spend_cap_minor", True), ("request", "stop_at_minor", 399),
    ("request", "cleanup_authority", ""), ("request", "billing_disablement_owner", ""),
    ("request", "expires_at", "2999-01-01T00:00:00Z"),
    ("request", "prepared_at", "2999-01-01T00:00:00Z"),
    ("request", "cutoff_at", "2000-01-01T00:00:00Z"),
    ("approval", "approver", "alias"), ("approval", "schema", "operation/v1"),
    ("approval", "decision", "approve"), ("approval", "issued_at", "2999-01-01T00:00:00Z"),
    ("approval", "issued_at", "2026-01-01T00:00:00"), ("approval", "extra", True),
    ("approval", "evidence", {}), ("approval", "evidence", []),
    ("exposure", "estimate_minor", 250), ("exposure", "estimate_minor", 0),
    ("exposure", "reserve_minor", 101), ("exposure", "reserve_minor", 0),
    ("exposure", "pending_minor", -1), ("exposure", "accrued_minor", False),
    ("exposure", "extra", 0), ("exposure", "pending_minor", 51),
    ("evidence", "offline", "unverified"), ("evidence", "owner", digest(b"finops")),
    ("evidence", "recovery", None), ("evidence", "billing", ""),
])
def test_bad_decision_fails_before_provider(staging, section, field, value):
    parts = dict(
        request=staging.request, approval=staging.approval,
        exposure=staging.request["exposure"], evidence=staging.approval["evidence"],
    )
    parts[section][field] = value
    staging.install()
    with pytest.raises(RuntimeError):
        guard.require_cloud_approval("test-stage", "preflight")


@pytest.mark.parametrize("profile", ["demo", "production", "lean"])
def test_no_other_profile_can_self_approve(staging, monkeypatch, profile):
    for name in ("ENVIRONMENT", "COST_PROFILE"):
        monkeypatch.setenv(name, profile)
        staging.request["resources"][name] = profile
    staging.install()
    with pytest.raises(RuntimeError):
        guard.verify_operation("preflight")


def test_boundaries_and_malformed_documents(staging):
    for name in ("prepared_at", "cutoff_at", "expires_at"):
        key = "prepared_at" if name == "prepared_at" else "cutoff_at"
        prior = staging.request[key]
        staging.request[key] = (
            staging.request[name] if name == "expires_at" else staging.approval["issued_at"]
        )
        staging.install()
        with pytest.raises(RuntimeError):
            guard.verify_operation("preflight")
        staging.request[key] = prior
    documents = staging.install()
    key = staging.approval["request_sha256"]
    encoded = documents[key]
    for data in (b"[]", b"null", b'{"action":"preflight",' + encoded[1:]):
        documents[key] = data
        with pytest.raises(RuntimeError):
            guard.verify_operation("preflight")
    del documents[key]
    with pytest.raises(RuntimeError):
        guard.verify_operation("preflight")


@pytest.mark.parametrize("preflight", [True, False])
@pytest.mark.parametrize("backend,stream", [
    ("native", "true"), ("native", "false"), ("federated", "true"),
    (None, "false"), ("federated", None),
])
def test_sole_operations_cannot_enable_native_reporting_indirectly(
    staging, monkeypatch, preflight, backend, stream,
):
    monkeypatch.setattr(sole, "preflight", lambda *_: None)
    staging.request["action"] = "verify"
    for key in ("ci", "protected_build"):
        staging.approval["evidence"][key] = digest(key.encode())
    staging.install()
    guard.verify_operation("verify", preflight=preflight)
    for name, value in (("ANALYTICS_BACKEND", backend), ("ENABLE_DATASTREAM", stream)):
        if value is None:
            monkeypatch.delenv(name)
        else:
            monkeypatch.setenv(name, value)
    with pytest.raises(RuntimeError):
        guard.verify_operation("verify", preflight=preflight)


def test_release_needs_both_ci_and_protected_build(staging):
    staging.request["action"] = "verify"
    for key in ["ci", "protected_build"]:
        staging.install()
        with pytest.raises(RuntimeError):
            guard.verify_operation("verify")
        staging.approval["evidence"][key] = digest(key.encode())
    staging.install()
    guard.verify_operation("verify")


def test_first_install_suspension_is_a_separate_zero_spend_target(staging, monkeypatch):
    for key, value in {
        "ENABLE_BILLABLE_OPERATIONS": "false", "BILLING_ACK": "NOT_ACKNOWLEDGED",
        "ALLOYDB_ACTIVATION_POLICY": "NEVER", "ALLOYDB_READ_POOL": "pool",
        "ENABLE_ALLOYDB_READ_POOL": "false", "ENABLE_WORKFLOW_DISPATCH": "false",
    }.items():
        monkeypatch.setenv(key, value)
    staging.request.update(action="suspend", spend_cap_minor=0, stop_at_minor=0)
    staging.request["exposure"] = dict.fromkeys(staging.request["exposure"], 0)
    del staging.request["observed_at"]
    del staging.approval["evidence"]["billing"]
    staging.install()
    monkeypatch.setenv("CLOUD_OPERATION_TARGET", "first-install")
    with pytest.raises(RuntimeError):
        guard.verify_operation("suspend")
    staging.request.update(target="first-install", resources=guard._resources("suspend"))
    staging.install()
    guard.verify_operation("suspend")
    monkeypatch.setattr(sole, "supervise", lambda *args: 0)
    assert sole.main(["suspend", "first-install"]) == 0
    for args in (["suspend"], ["suspend", "wrong"], ["suspend", "first-install", "extra"]):
        with pytest.raises(ValueError):
            sole.main(args)
    for name, value in (
        ("CLOUD_OPERATION_TARGET", ""), ("CLOUD_OPERATION_TARGET", "wrong"),
        ("ALLOYDB_READ_POOL", "another"), ("ENABLE_DATASTREAM", "true"),
        ("ENABLE_WORKFLOW_DISPATCH", "true"), ("WORKER_SERVICE_NAME", "worker"),
        ("SHUTDOWN_UPTIME_NAME", "check"), ("ENVIRONMENT", "production"),
        ("ALLOYDB_ACTIVATION_POLICY", "ALWAYS"), ("ENABLE_BILLABLE_OPERATIONS", "true"),
    ):
        with monkeypatch.context() as scoped:
            scoped.setenv(name, value)
            with pytest.raises(RuntimeError):
                guard.verify_operation("suspend")


@pytest.mark.parametrize("action", ["suspend", "cost-status"])
def test_each_emergency_is_separate_and_zero_cost(staging, monkeypatch, action):
    # Unexpected reporting settings must not block emergency shutdown or inspection.
    monkeypatch.setenv("ANALYTICS_BACKEND", "native")
    monkeypatch.setenv("ENABLE_DATASTREAM", "true")
    staging.request.update(action=action, spend_cap_minor=0, stop_at_minor=0)
    staging.request["exposure"] = dict.fromkeys(staging.request["exposure"], 0)
    del staging.request["observed_at"]
    del staging.approval["evidence"]["billing"]
    staging.install()
    with pytest.raises(RuntimeError):
        guard.verify_operation(action)
    monkeypatch.setenv("ENABLE_BILLABLE_OPERATIONS", "false")
    monkeypatch.setenv("BILLING_ACK", "NOT_ACKNOWLEDGED")
    monkeypatch.setenv("ALLOYDB_ACTIVATION_POLICY", "NEVER")
    guard.verify_operation(action)
    with pytest.raises(RuntimeError):
        guard.verify_operation("suspend" if action == "cost-status" else "cost-status")
    staging.request["exposure"]["estimate_minor"] = 1
    staging.install()
    with pytest.raises(RuntimeError):
        guard.verify_operation(action)


def test_hosted_attempt_and_workflow_binding(monkeypatch):
    env = dict(
        GITHUB_ACTIONS="true", GITHUB_RUN_NUMBER="23", GITHUB_RUN_ATTEMPT="1",
        GITHUB_WORKFLOW_REF=sole.REPOSITORY + "/.github/workflows/cloud-validation.yml"
        "@refs/heads/main", GITHUB_REPOSITORY=sole.REPOSITORY,
        GITHUB_EVENT_NAME="workflow_dispatch",
        GITHUB_REF="refs/heads/main", GITHUB_SHA="a" * 40, GITHUB_WORKFLOW_SHA="a" * 40,
    )
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert sole.execution_host() == env["GITHUB_WORKFLOW_REF"] + "#23"
    for name in set(env) - {"GITHUB_ACTIONS"}:
        monkeypatch.setenv(name, "wrong")
        with pytest.raises(ValueError):
            sole.execution_host()
        monkeypatch.setenv(name, env[name])
    monkeypatch.setenv("GITHUB_RUN_NUMBER", "24")
    assert sole.execution_host().endswith("#24")
    # Even matching workflow and source refs must select the approved default branch.
    monkeypatch.setenv("GITHUB_REF", "refs/heads/other")
    monkeypatch.setenv("GITHUB_WORKFLOW_REF", env["GITHUB_WORKFLOW_REF"].replace(
        "@refs/heads/main", "@refs/heads/other"
    ))
    with pytest.raises(ValueError):
        sole.execution_host()


@pytest.mark.parametrize("status", [0, 1, 124])
def test_one_claim_even_after_failure_or_expiry(staging, monkeypatch, status):
    # Exercise real exclusive files. Linux ownership and locks run in a separate POSIX check.
    locked = []
    lock = SimpleNamespace(LOCK_EX=1, LOCK_NB=2, flock=lambda fd, flags: locked.append(fd))
    monkeypatch.setitem(sole.sys.modules, "fcntl", lock)
    path = staging.root / "claim.jsonl"
    monkeypatch.setattr(sole, "journal_path", lambda _: path)
    permit = path.parent / staging.approval["request_sha256"]
    permit.write_bytes(b"synthetic")
    monkeypatch.setattr(sole, "PERMITS", path.parent)
    monkeypatch.setattr(sole, "open_permit", lambda *_: (staging.root / ".env").open("rb"))
    monkeypatch.setattr(sole, "_verify_permit", lambda *_: None)
    original = os.open

    def fake_open(p, flags, *args):
        if p == path.parent:
            return original(staging.root / ".env", os.O_RDONLY)
        return original(p, flags, *args)

    monkeypatch.setattr(os, "open", fake_open)
    monkeypatch.setattr(os, "O_DIRECTORY", 0, raising=False)
    monkeypatch.setattr(os, "fsync", lambda _: None)
    killed = []

    def wait(timeout=None):
        if status == 124 and timeout is not None:
            raise subprocess.TimeoutExpired("synthetic", timeout)
        return status
    monkeypatch.setattr(sole, "_stop", killed.append)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: SimpleNamespace(pid=9, wait=wait))
    assert sole.main(["preflight"]) == status
    with pytest.raises(FileExistsError):
        sole.main(["preflight"])
    assert len(locked) == 3
    assert not permit.exists()
    assert killed == ([9] if status == 124 else [])
    events = [json.loads(line)["event"] for line in path.read_text().splitlines()]
    assert events == ["claimed", "timeout" if status == 124 else "finished"]


def test_workflow_installs_protected_request_before_authentication():
    workflow = yaml.safe_load(Path(".github/workflows/cloud-validation.yml").read_text())
    steps = workflow["jobs"]["approved-cloud-change"]["steps"]
    auth = next(i for i, s in enumerate(steps) if "google-github-actions/auth" in s.get("uses", ""))
    review = steps[auth - 1]
    assert review["env"]["REQUEST"] == "\u0024{{ secrets.CLOUD_REQUEST_JSON }}"
    assert 'verify_operation "$ACTION" --preflight' in review["run"]
    assert "request_sha256 == $digest" in review["run"]
    assert any("setup/maintainer.py" in step.get("run", "") for step in steps[auth + 1:])
    assert "CLOUD_REQUEST_SHA256" in steps[-1]["run"]
