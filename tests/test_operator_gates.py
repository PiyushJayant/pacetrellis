"""No provider initialization is permitted with partial or stale approval."""

import sys
from unittest.mock import Mock

import pytest

from setup import (
    bigquery_setup,
    cdc_reconcile,
    load_test,
    native_bigquery_setup,
    observability_inventory,
    smoke_test,
)

APPROVED = {
    "GOOGLE_CLOUD_PROJECT": "test-project",
    "PHASE5_ACTIVE": "true",
    "ENABLE_BILLABLE_PHASE": "true",
    "BILLING_ACK": "I_ACKNOWLEDGE_GCP_CHARGES",
    "PHASE5_APPROVED_PROJECT": "test-project",
    "PHASE5_APPROVED_ACTION": "analytics",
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
    (observability_inventory, "monitoring-validate", ""),
    (load_test, "load", "--execute"),
    (smoke_test, "verify", SMOKE),
])
def test_stale_or_incomplete_authority_prevents_contact(monkeypatch, gate, module, action, args):
    forbidden = Mock(side_effect=AssertionError("provider called"))
    monkeypatch.setattr(bigquery_setup.bigquery, "Client", forbidden)
    monkeypatch.setattr(observability_inventory, "gcloud_json", forbidden)
    monkeypatch.setattr(smoke_test, "identity_token", forbidden)
    monkeypatch.setattr(smoke_test, "ToolboxSyncClient", forbidden)
    monkeypatch.setattr(sys, "argv", ["command", *args.split()])
    for key, value in {**APPROVED, "PHASE5_APPROVED_ACTION": action,
                       "ENABLE_DATASTREAM": "true"}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv(gate, "another-project" if "PROJECT" in gate else "stale")
    with pytest.raises(RuntimeError, match="Phase 5"):
        module.main()
    forbidden.assert_not_called()


def test_load_override_cannot_redirect_approved_project(monkeypatch):
    for key, value in {**APPROVED, "PHASE5_APPROVED_ACTION": "load"}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(sys, "argv", ["load", "--execute", "--project", "other-project"])
    monkeypatch.setattr(load_test.bigquery, "Client", Mock(side_effect=AssertionError))
    with pytest.raises(RuntimeError, match="Phase 5"):
        load_test.main()


def test_approved_analytics_action_invokes_intended_target_only(monkeypatch):
    for key, value in APPROVED.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(sys, "argv", ["analytics"])
    install = Mock()
    monkeypatch.setattr(bigquery_setup, "create_analytics_contracts", install)
    bigquery_setup.main()
    assert install.call_args.args[0] == "test-project"


@pytest.mark.parametrize("name,source", [
    ("run.py", "def main():\n    # require_phase5()\n    print('PHASE5_ACTIVE')"),
    ("run.py", "def other(): require_phase5()\ndef main(): pass"),
    ("run.sh", "# require_phase5\necho PHASE5_ACTIVE"),
])
def test_evidence_refuses_comment_only_or_unrelated_guards(tmp_path, name, source):
    from setup.phase3_validate import verify_operator_guard

    target = tmp_path / name
    target.write_text(source, encoding="utf-8")
    with pytest.raises(RuntimeError, match="billable execution gate missing"):
        verify_operator_guard(target, "main")
