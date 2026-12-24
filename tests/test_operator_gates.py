"""No provider initialization is permitted with partial or stale approval."""

import sys
from unittest.mock import Mock

import pytest

from setup import (
    bigquery_setup,
    candidate_probe,
    cdc_reconcile,
    cloud_guard,
    identity_setup,
    load_test,
    monitoring_apply,
    monitoring_inventory,
    native_bigquery_setup,
    rollout_stage_gate,
    smoke_test,
)

APPROVED = {
    "GOOGLE_CLOUD_PROJECT": "test-project",
    "CLOUD_OPERATION_ACTIVE": "true",
    "ENABLE_BILLABLE_OPERATIONS": "true",
    "BILLING_ACK": "I_ACKNOWLEDGE_GCP_CHARGES",
    "CLOUD_APPROVED_PROJECT": "test-project",
    "CLOUD_APPROVED_ACTION": "analytics",
}


@pytest.fixture(autouse=True)
def configure(monkeypatch):
    monkeypatch.setenv("BIGQUERY_CONNECTION_ID", "synthetic")


SMOKE = (
    "--project test-project --region us-central1 --toolbox-url https://example.invalid "
    "--service-account synthetic --dataset reports --connection db --timezone Asia/Kolkata "
    "--auth-mode disabled --identity-project test-project --bootstrap-subject synthetic "
    "--tenant-id tenant --demo-subject-id user"
)


@pytest.mark.parametrize("gate", APPROVED)
@pytest.mark.parametrize("module,action,args", [
    (bigquery_setup, "analytics", ""),
    (native_bigquery_setup, "native", ""),
    (cdc_reconcile, "cdc-reconcile", "run 2026-01-01 2026-01-01 --output unused"),
    (monitoring_inventory, "monitoring-validate", ""),
    (monitoring_apply, "monitoring-apply", ""),
    (load_test, "load", "--execute"),
    (smoke_test, "verify", SMOKE),
    (
        rollout_stage_gate,
        "runtime-promote",
        "--bundle unused --commit " + "a" * 40 + " --revision app-001 --run-id 1 --percent 5",
    ),
])
def test_stale_or_incomplete_authority_prevents_contact(monkeypatch, gate, module, action, args):
    forbidden = Mock(side_effect=AssertionError("provider called"))
    monkeypatch.setattr(bigquery_setup.bigquery, "Client", forbidden)
    monkeypatch.setattr(monitoring_inventory, "gcloud_json", forbidden)
    monkeypatch.setattr(monitoring_inventory, "fetch_inventory", forbidden)
    monkeypatch.setattr(monitoring_apply, "_execute", forbidden)
    monkeypatch.setattr(candidate_probe, "_command", forbidden)
    monkeypatch.setattr(smoke_test, "identity_token", forbidden)
    monkeypatch.setattr("toolbox_core.ToolboxSyncClient", forbidden)
    monkeypatch.setattr(sys, "argv", ["command", *args.split()])
    for key, value in {**APPROVED, "CLOUD_APPROVED_ACTION": action,
                       "ENABLE_DATASTREAM": "true"}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv(gate, "another-project" if "PROJECT" in gate else "stale")
    with pytest.raises(RuntimeError, match="Cloud operation"):
        module.main()
    forbidden.assert_not_called()


@pytest.mark.parametrize("gate", APPROVED)
def test_identity_setup_refuses_stale_or_incomplete_authority(monkeypatch, gate):
    forbidden = Mock(side_effect=AssertionError("provider called"))
    monkeypatch.setattr(identity_setup.google.auth, "default", forbidden)
    for key, value in {
        **APPROVED,
        "CLOUD_APPROVED_ACTION": "identity",
        "IDENTITY_PLATFORM_PROJECT_ID": "test-project",
        "IDENTITY_PLATFORM_TENANT_ID": "",
        "BOOTSTRAP_IDP_SUBJECT": "synthetic-uid",
        "IDENTITY_TENANT_CLAIM": "tenant_id",
        "IDENTITY_ROLE_CLAIM": "role",
        "DEFAULT_TENANT_ID": "11111111-1111-4111-8111-111111111111",
        "ENABLE_IDENTITY_CONTROLLED_REGISTRATION": "false",
        "IDENTITY_PASSWORD_MIN_LENGTH": "12",
        "IDENTITY_PASSWORD_MAX_LENGTH": "128",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv(gate, "another-project" if "PROJECT" in gate else "stale")
    with pytest.raises(RuntimeError, match="Cloud operation"):
        identity_setup.configure(apply=True)
    forbidden.assert_not_called()


def test_candidate_probe_execute_fails_gate_before_contact(monkeypatch):
    forbidden = Mock(side_effect=AssertionError("provider called"))
    monkeypatch.setattr(candidate_probe, "_command", forbidden)
    monkeypatch.setattr(candidate_probe, "_read", forbidden)
    for key, value in {**APPROVED, "CLOUD_APPROVED_ACTION": "stale"}.items():
        monkeypatch.setenv(key, value)
    result = candidate_probe.probe(execute=True)
    assert result["passed"] is False
    assert result["cloud_accessed"] is False
    assert result["failure"] == "gate"
    forbidden.assert_not_called()


def test_cloud_approval_rejects_empty_action(monkeypatch):
    for key, value in {**APPROVED, "CLOUD_APPROVED_ACTION": ""}.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(RuntimeError, match="Cloud operation"):
        cloud_guard.require_cloud_approval("test-project", "")
    with pytest.raises(RuntimeError, match="Cloud operation"):
        cloud_guard.require_cloud_approval("test-project")


def test_load_override_cannot_redirect_approved_project(monkeypatch):
    for key, value in {**APPROVED, "CLOUD_APPROVED_ACTION": "load"}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(sys, "argv", ["load", "--execute", "--project", "other-project"])
    monkeypatch.setattr("google.cloud.bigquery.Client", Mock(side_effect=AssertionError))
    with pytest.raises(RuntimeError, match="Cloud operation"):
        load_test.main()


def test_approved_analytics_action_invokes_intended_target_only(monkeypatch, approved_operation):
    for key, value in APPROVED.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(sys, "argv", ["analytics"])
    install = Mock()
    monkeypatch.setattr(bigquery_setup, "create_analytics_contracts", install)
    bigquery_setup.main()
    assert install.call_args.args[0] == "test-project"


@pytest.mark.parametrize("name,source", [
    ("run.py", "def main():\n    # require_cloud_approval()\n    print('CLOUD_OPERATION_ACTIVE')"),
    ("run.py", "def other(): require_cloud_approval()\ndef main(): pass"),
    ("run.py", "def main():\n    def unused(): require_cloud_approval()\n    return 1"),
    ("run.sh", "# require_cloud_approval\necho CLOUD_OPERATION_ACTIVE"),
])
def test_evidence_refuses_comment_only_or_unrelated_guards(tmp_path, name, source):
    from setup.offline_release_checks import verify_operator_guard

    target = tmp_path / name
    target.write_text(source, encoding="utf-8")
    with pytest.raises(RuntimeError, match="billable execution gate missing"):
        verify_operator_guard(target, "main")
