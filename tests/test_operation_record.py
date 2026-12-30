"""Use only synthetic bytes in an isolated reviewer store and deployment directory."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from setup import candidate_probe, staging_probe
from setup import cloud_guard as guard


@pytest.fixture
def review(monkeypatch, tmp_path):
    sha = "a" * 40
    for name in guard.OPTIONAL_KEYS + ["CLOUD_OPERATION_TARGET"]:
        monkeypatch.delenv(name, raising=False)
    for key, value in {
        **dict.fromkeys(guard.RESOURCE_KEYS, "demo"),
        **guard.BILLING_GATES,
        "CLOUD_APPROVED_PROJECT": "test-project",
        "CLOUD_APPROVED_ACTION": "resume",
        "GOOGLE_CLOUD_PROJECT": "test-project",
        "BUDGET_AMOUNT": "10USD",
        "CLOUD_APPROVAL_SHA256": "a" * 64,
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(guard, "ROOT", tmp_path)
    monkeypatch.setattr(guard, "_operator", lambda: "operator")
    monkeypatch.setattr(guard, "_release", lambda: sha)
    (tmp_path / ".env").write_bytes(b"synthetic")
    now = datetime.now(UTC)
    record = dict(
        schema="operation/v1", reviewer="reviewer", operator="operator",
        issued_at=(now - timedelta(minutes=5)).isoformat(),
        expires_at=(now + timedelta(minutes=30)).isoformat(),
        config_sha256=hashlib.sha256(b"synthetic").hexdigest(), release=sha,
        resources=guard._resources("resume"), action="resume", target="",
        cleanup_owner="owner", cleanup_authority="finops",
        billing_disablement_owner="finops", rollback_target="prior-revision",
        currency="USD", spend_cap_minor=500, stop_at_minor=450,
    )
    monkeypatch.setattr(guard, "_reviewed_bytes", lambda digest: json.dumps(record).encode())
    return record


@pytest.mark.parametrize("field,value", [
    ("release", "f" * 40), ("action", "build"), ("target", "extra"),
    ("operator", "other"), ("reviewer", "OPERATOR"), ("cleanup_owner", ""),
    ("cleanup_authority", ""), ("currency", "INR"), ("resources", {}),
    ("spend_cap_minor", True), ("stop_at_minor", 501), ("stop_at_minor", 0),
    ("expires_at", "2000-01-01T00:00:00Z"), ("issued_at", "2000-01-01T00:00:00Z"),
    ("expires_at", "2999-01-01T00:00:00Z"), ("config_sha256", "b" * 64), ("unknown", 0),
])
def test_exact_review_required(review, field, value):
    guard.require_cloud_approval("test-project", "resume")
    review[field] = value
    with pytest.raises(RuntimeError, match="independent"):
        guard.require_cloud_approval("test-project", "resume")


@pytest.mark.parametrize("key,changed", [
    ("CDC_RESUME_RUN_ID", "b" * 32), ("CDC_RESUME_LSN", "1/AC"),
])
def test_cdc_resume_binds_reviewed_owner_and_slot_position(review, monkeypatch, key, changed):
    monkeypatch.setenv("CDC_RESUME_RUN_ID", "a" * 32)
    monkeypatch.setenv("CDC_RESUME_LSN", "1/AB")
    review.update(action="cdc-start", resources=guard._resources("cdc-start"))
    guard.verify_operation("cdc-start")
    monkeypatch.setenv(key, changed)
    with pytest.raises(RuntimeError, match="independent"):
        guard.verify_operation("cdc-start")


@pytest.mark.parametrize("action", ["suspend", "monitoring-apply", "full"])
def test_uptime_removal_id_must_match_independent_review(identity_review, monkeypatch, action):
    review = identity_review
    check = "projects/test-project/uptimeCheckConfigs/ping"
    monkeypatch.setenv("SHUTDOWN_UPTIME_NAME", check)
    review.update(action=action, resources=guard._resources(action))
    if action == "suspend":
        review.update(spend_cap_minor=0, stop_at_minor=0)
    assert review["resources"]["SHUTDOWN_UPTIME_NAME"] == check
    guard.verify_operation(action)
    monkeypatch.setenv("SHUTDOWN_UPTIME_NAME", check + "2")
    with pytest.raises(RuntimeError, match="independent"):
        guard.verify_operation(action)


@pytest.fixture
def identity_review(review, monkeypatch):
    for key, value in {
        "AUTH_MODE": "identity_platform", "APP_MODE": "full",
        "ASSISTANT_SA_NAME": "test-assistant", "TOOLBOX_SA_NAME": "test-toolbox",
        "IDENTITY_PLATFORM_PROJECT_ID": "test-project", "IDENTITY_PLATFORM_TENANT_ID": "realm",
        "IDENTITY_TENANT_CLAIM": "app_tenant_id", "IDENTITY_ROLE_CLAIM": "app_role",
        "IDENTITY_PLATFORM_WEB_API_KEY_SECRET": "test-web-key",
        "ENABLE_IDENTITY_CONTROLLED_REGISTRATION": "true",
        "DEFAULT_TENANT_ID": "11111111-1111-4111-8111-111111111111",
        "BOOTSTRAP_IDP_SUBJECT": "private-fixture-owner",
    }.items():
        monkeypatch.setenv(key, value)
    return review


@pytest.mark.parametrize("action", [
    "assistant", "bootstrap-assistant", "provision", "deploy", "full",
])
def test_approval_binds_actual_runtime_account_and_capabilities(identity_review, action):
    resources = guard._resources(action)
    assert resources["identity_runtime_account"] == (
        "test-assistant@test-project.iam.gserviceaccount.com"
    )
    assert resources["IDENTITY_PLATFORM_TENANT_ID"] == "realm"
    assert resources["identity_runtime_capabilities"] == "accounts:lookup,accounts:update"
    assert resources["IDENTITY_PLATFORM_WEB_API_KEY_SECRET"] == "test-web-key"
    identity_review.update(action=action, resources=resources)
    guard.verify_operation(action)
    resources["identity_runtime_capabilities"] = "accounts:lookup"
    with pytest.raises(RuntimeError, match="independent"):
        guard.verify_operation(action)


@pytest.mark.parametrize("mode,app,expected", [
    ("disabled", "full", "none"), ("identity_platform", "analytics_only", "accounts:lookup"),
    ("identity_platform", "full", "accounts:lookup"),
])
def test_no_write_authority_without_password_exchange(
    identity_review, monkeypatch, mode, app, expected,
):
    monkeypatch.setenv("AUTH_MODE", mode)
    monkeypatch.setenv("APP_MODE", app)
    monkeypatch.delenv("IDENTITY_PLATFORM_WEB_API_KEY_SECRET")
    resources = guard._resources("assistant")
    assert resources["identity_runtime_capabilities"] == expected
    identity_review.update(action="assistant", resources=resources)
    guard.verify_operation("assistant")
    monkeypatch.setenv("IDENTITY_PLATFORM_WEB_API_KEY_SECRET", "test-web-key")
    with pytest.raises(RuntimeError, match="independent"):
        guard.verify_operation("assistant")


@pytest.mark.parametrize("action", ["identity", "migrate", "deploy", "full"])
def test_bootstrap_identity_is_pinned_without_disclosing_uid(identity_review, monkeypatch, action):
    resources = guard._resources(action)
    assert "private-fixture-owner" not in json.dumps(resources)
    assert resources["identity_bootstrap_subject_sha256"] == hashlib.sha256(
        b"private-fixture-owner"
    ).hexdigest()
    identity_review.update(action=action, resources=resources)
    guard.verify_operation(action)
    monkeypatch.setenv("BOOTSTRAP_IDP_SUBJECT", "substitution")
    with pytest.raises(RuntimeError, match="independent"):
        guard.verify_operation(action)


@pytest.mark.parametrize("key,value", [
    ("ASSISTANT_SA_NAME", "another-assistant"), ("IDENTITY_PLATFORM_TENANT_ID", "other"),
    ("IDENTITY_PLATFORM_WEB_API_KEY_SECRET", "other"), ("IDENTITY_ROLE_CLAIM", "other_role"),
])
def test_runtime_review_rejects_resource_substitution(identity_review, monkeypatch, key, value):
    identity_review.update(action="assistant", resources=guard._resources("assistant"))
    monkeypatch.setenv(key, value)
    with pytest.raises(RuntimeError, match="independent"):
        guard.verify_operation("assistant")


@pytest.mark.parametrize("key,value", [
    ("ASSISTANT_SA_NAME", "test-toolbox"), ("IDENTITY_PLATFORM_PROJECT_ID", "other-project"),
    ("IDENTITY_PLATFORM_TENANT_ID", "invalid/realm"), ("AUTH_MODE", "disabled"),
    ("IDENTITY_PLATFORM_WEB_API_KEY_SECRET", ""),
    ("ENABLE_IDENTITY_CONTROLLED_REGISTRATION", "false"),
])
def test_private_runtime_rejects_unsafe_identity_scope(identity_review, monkeypatch, key, value):
    monkeypatch.setenv("ENVIRONMENT", "production")
    guard._resources("assistant")
    monkeypatch.setenv(key, value)
    with pytest.raises(ValueError):
        guard._resources("assistant")


def test_emergency_record_cannot_enable_billable_actions(review, monkeypatch):
    monkeypatch.setenv("ENABLE_BILLABLE_OPERATIONS", "false")
    review.update(action="suspend", spend_cap_minor=0, stop_at_minor=0)
    guard.verify_operation("suspend")
    with pytest.raises(RuntimeError):
        guard.verify_operation("resume")


@pytest.mark.parametrize("action", ["suspend", "cost-status"])
@pytest.mark.parametrize("name,value", [
    ("COST_PROFILE", "demo"), ("ENVIRONMENT", "production"),
    ("STAGING_PROJECT", ""), ("PRODUCTION_PROJECT", ""),
    ("STAGING_PROJECT", "other-project"), ("PRODUCTION_PROJECT", "test-project"),
    ("APP_MODE", "analytics_only"), ("AUTH_MODE", "disabled"),
])
def test_emergency_review_still_requires_staging_scope(review, monkeypatch, action, name, value):
    for key, setting in {
        "ENVIRONMENT": "staging", "COST_PROFILE": "staging", "STAGING_PROJECT": "test-project",
        "PRODUCTION_PROJECT": "prod-project", "AUTH_MODE": "identity_platform",
        "APP_MODE": "full", "ENABLE_BILLABLE_OPERATIONS": "false",
    }.items():
        monkeypatch.setenv(key, setting)
    review.update(action=action, resources=guard._resources(action), spend_cap_minor=0,
                  stop_at_minor=0)
    guard.verify_operation(action)
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError):
        guard._resources(action)
    with pytest.raises(RuntimeError, match="independent"):
        guard.verify_operation(action)


def test_forged_flags_alone_or_duplicate_fields_fail(review, monkeypatch):
    monkeypatch.setattr(guard, "_reviewed_bytes", lambda _: b'{"operator":"a","operator":"b"}')
    with pytest.raises(RuntimeError):
        guard.verify_operation("resume")
    monkeypatch.delenv("CLOUD_APPROVAL_SHA256")
    with pytest.raises(RuntimeError):
        guard.require_cloud_approval("test-project", "resume")


@pytest.mark.parametrize("key,value", [
    ("STAGING_ASSISTANT_HOST", "other.run.app"),
    ("STAGING_SMOKE_ID_TOKEN", "other"), ("STAGING_ASSISTANT_INVOKER_TOKEN", "other"),
    ("PRODUCTION_ASSISTANT_HOST", ""), ("PRODUCTION_PROJECT", ""),
    ("STAGING_PROJECT", "other-project"), ("REGION", "elsewhere"),
])
def test_independent_staging_inventory_precedes_transport(review, monkeypatch, key, value):
    for name, item in {
        **staging_probe.GATES, "CLOUD_APPROVED_ACTION": "staging-probe",
        "STAGING_PROJECT": "test-project", "PRODUCTION_PROJECT": "prod-project",
        "STAGING_ASSISTANT_HOST": "staging.run.app", "PRODUCTION_ASSISTANT_HOST": "prod.run.app",
        "STAGING_SMOKE_ID_TOKEN": "user", "STAGING_ASSISTANT_INVOKER_TOKEN": "invoker",
        "PROBE_MAX_READ_LATENCY_MS": "1000",
    }.items():
        monkeypatch.setenv(name, item)
    review.update(action="staging-probe", resources=guard._resources("staging-probe"))
    guard.verify_operation("staging-probe")
    monkeypatch.setenv(key, value)
    monkeypatch.setattr(candidate_probe, "_read", lambda *_: pytest.fail("unexpected transport"))
    result = staging_probe.staging_probe(True)
    assert result["failure"] == "gate" and not result["cloud_accessed"]


@pytest.mark.parametrize("optimized", ["0", "1"])
@pytest.mark.parametrize("override,reason", [
    ("LOAD_TEST_P95_LIMIT_SECONDS=11", "load-test latency"),
    ("BOOTSTRAP_IDP_SUBJECT=replace-with-identity-platform-uid", "BOOTSTRAP_IDP_SUBJECT"),
    ("IDENTITY_BEFORE_CREATE_URL=", "IDENTITY_BEFORE_CREATE_URL"),
    ("IDENTITY_BEFORE_CREATE_URL=http://fixture.invalid", "IDENTITY_BEFORE_CREATE_URL"),
    ("IDENTITY_BEFORE_CREATE_URL=https://user:pass@fixture.invalid", "IDENTITY_BEFORE_CREATE_URL"),
    ("IDENTITY_BEFORE_CREATE_URL='https://fixture.invalid/bad path'", "IDENTITY_BEFORE_CREATE_URL"),
    ("IDENTITY_BEFORE_CREATE_URL='https://fixture.invalid/hook '", "IDENTITY_BEFORE_CREATE_URL"),
    ("IDENTITY_ROLE_CLAIM=app_tenant_id", "Identity claim names"),
    ("IDENTITY_TENANT_CLAIM=app_membership_id", "Identity claim names"),
    ("IDENTITY_ROLE_CLAIM=auth_time", "Identity claim names"),
    ("IDENTITY_TENANT_CLAIM=" + "x" * 1000, "Bootstrap account attributes exceed provider limit"),
    ("IDENTITY_ROLE_CLAIM=" + "x" * 1000, "Bootstrap account attributes exceed provider limit"),
    ("ENABLE_UPTIME_CHECK=true", "SHUTDOWN_UPTIME_NAME"),
    ("ENABLE_UPTIME_CHECK=true\nAUTO_SUSPEND_AFTER_DEPLOY=false", "Cloud operation approval"),
    ("ENABLE_UPTIME_CHECK=true\nENABLE_MONITORING=false", "Cloud operation approval"),
    ("IDENTITY_PLATFORM_TENANT_ID=../other", "IDENTITY_PLATFORM_TENANT_ID"),
    ("DATASTREAM_PEERING_CIDR=10.0.0.0/24", "DATASTREAM_PEERING_CIDR"),
    ("", "Cloud operation approval"),
    ("RESOURCE_LABELS=environment=staging", "RESOURCE_LABELS"),
    ("MONITORING_ALIGNMENT_SECONDS=90", "alignment"),
    ("MONITORING_ALLOYDB_CPU_THRESHOLD_PERCENT=0", "CPU"),
    ("PROBE_MAX_READ_LATENCY_MS=5001", "PROBE_MAX_READ_LATENCY_MS"),
    ("MODEL_TEMPERATURE=1e-1", "MODEL_TEMPERATURE"),
    ("MODEL_TEMPERATURE=3", "MODEL_TEMPERATURE"),
    ("ANALYTICS_RETRY_BASE_SECONDS=5\nANALYTICS_RETRY_MAX_SECONDS=1", "ANALYTICS_RETRY"),
    ("PSEUDONYMIZATION_KEY=your-012345678901234567890123456789012", "PSEUDONYMIZATION_KEY"),
    ("ENABLE_CONTEXT_EMBEDDINGS=True", "ENABLE_CONTEXT_EMBEDDINGS"),
    ("ENABLE_STRUCTURED_LOGGING=False", "ENABLE_STRUCTURED_LOGGING"),
    ("APP_MODE=FULL", "APP_MODE"),
    ("PRIVACY_TIMEZONE=Foo/Bar", "PRIVACY_TIMEZONE"),
    ("LIFECYCLE_TIMEZONE=Foo/Bar", "LIFECYCLE_TIMEZONE"),
    ("DEFAULT_TIMEZONE=Foo/Bar", "DEFAULT_TIMEZONE"),
    ("DEFAULT_TIMEZONE=America/Argentina/Buenos_Aires\nLOG_LEVEL=info\n"
     "MONITORING_P95_LATENCY_MS=6000\nPROBE_MAX_READ_LATENCY_MS=5000", "Cloud operation approval"),
    ("ENVIRONMENT=staging\nCOST_PROFILE=staging\nIDENTITY_PLATFORM_WEB_API_KEY_SECRET=synthetic",
     "STAGING_PROJECT"),
])
def test_real_wrapper_rejects_before_any_provider(tmp_path, optimized, override, reason):
    bash = shutil.which("bash")
    if os.name == "nt":
        bash = shutil.which(str(Path(os.environ["ProgramFiles"]) / "Git/bin/bash.exe"))
    if not bash:
        pytest.skip("Bash required")
    directory = tmp_path / "setup"
    directory.mkdir()
    for source in (
        "__init__.py", "cloud_operations.sh", "common.sh", "cloud_guard.py", "validate_config.py",
        "env_values.py", "monitoring_contract.py", "monitoring_spec.py",
    ):
        shutil.copyfile(Path("setup") / source, directory / source)
    package = tmp_path / "pacetrellis"
    package.mkdir()
    for source in ("__init__.py", "config_values.py", "resource_names.py", "resilience.py"):
        shutil.copyfile(Path("pacetrellis") / source, package / source)
    config = Path(".env.example").read_text(encoding="utf8")
    config = config.replace("your-project-id", "test-project").replace("change-me", "fake")
    config = config.replace("replace-with-identity-platform-uid", "test-user")
    (tmp_path / ".env").write_text(
        config + "\nIDENTITY_BEFORE_CREATE_URL=https://fixture.invalid\n"
        "ENABLE_BILLABLE_OPERATIONS=true\nBILLING_ACK=I_ACKNOWLEDGE_GCP_CHARGES\n"
        + override + "\n", encoding="utf8", newline="\n",
    )
    env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "TEMP", "TMP")
           if key in os.environ}
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-c", """
        gcloud() { echo provider >>calls; exit 90; }
        python() { "$INTERPRETER" "$@"; }
        source setup/cloud_operations.sh "${OPERATION}"
        """],
        env={**env, "PYTHONOPTIMIZE": optimized, "INTERPRETER": Path(sys.executable).as_posix(),
             "OPERATION": "full" if override.startswith(("IDENTITY_", "ENABLE_UPTIME_CHECK="))
             else "resume"},
        cwd=tmp_path, text=True, capture_output=True, timeout=30,
    )
    assert result.returncode and not (tmp_path / "calls").exists()
    assert reason in result.stderr, result.stderr


@pytest.mark.parametrize("fault", ["ok", "tamper", "operator_owned", "symlink", "writable_parent"])
def test_reviewer_store_requires_trusted_provenance(monkeypatch, tmp_path, fault):
    import stat
    from types import SimpleNamespace

    digest = hashlib.sha256(b"reviewed").hexdigest()
    path = tmp_path / (digest + ".json")
    path.write_bytes(b"other" if fault == "tamper" else b"reviewed")
    monkeypatch.setattr(guard, "STORE", tmp_path)
    monkeypatch.setattr(guard, "os", SimpleNamespace(name="posix", geteuid=lambda: 900))

    def metadata(node):
        mode = stat.S_IFDIR | 0o755
        uid = 0
        if node == path:
            mode = stat.S_IFLNK if fault == "symlink" else stat.S_IFREG | 0o440
            if fault == "operator_owned":
                uid = 900
        elif node == path.parent and fault == "writable_parent":
            mode |= stat.S_IWGRP
        return SimpleNamespace(st_size=8, st_mode=mode, st_uid=uid)

    with monkeypatch.context() as context:
        context.setattr(Path, "lstat", metadata)
        if fault == "ok":
            assert guard._reviewed_bytes(digest) == b"reviewed"
        else:
            with pytest.raises(ValueError):
                guard._reviewed_bytes(digest)


@pytest.mark.parametrize("fault", ["ok", "dirty", "release"])
def test_checkout_fingerprint_precedes_provider_and_strips_credentials(monkeypatch, fault):
    sha = "c" * 40
    monkeypatch.setenv("GITHUB_SHA", sha)
    monkeypatch.setenv("RELEASE_SHA", "b" * 40 if fault == "release" else sha)
    monkeypatch.setenv("ASSISTANT_INVOKER_TOKEN", "synthetic")

    def git(args, **options):
        assert args[0] == "git"
        assert not any(key.endswith("TOKEN") for key in options["env"])
        if args[1] == "rev-parse":
            return sha
        assert args[1] == "status"
        return "?? drift" if fault == "dirty" else ""

    monkeypatch.setattr(guard.subprocess, "check_output", git)
    if fault == "ok":
        assert guard._release() == sha
    else:
        with pytest.raises(ValueError):
            guard._release()
