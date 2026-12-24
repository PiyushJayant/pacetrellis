from __future__ import annotations

from pathlib import Path

import pytest
from migration_fixtures import FakeCursor

from setup.dr_contract import DrPlan, result_evidence
from setup.load_test import LoadTestContract, evaluate
from setup.migration_runner import Migration, apply_migrations, plan_migrations
from setup.monitoring_contract import ObservabilityContract
from setup.monitoring_spec import LOG_METRICS, POLICIES


def migration(version: str, sql: str = "SELECT 1") -> Migration:
    return Migration(version, Path(f"{version}.sql"), sql, f"checksum-{version}")


def test_migration_plan_rejects_database_ahead_of_image():
    cursor = FakeCursor({"9999_future": "checksum"})
    with pytest.raises(RuntimeError, match="newer than this image"):
        plan_migrations(cursor, [migration("0001_baseline")])


def test_migration_is_atomic_with_history_record():
    cursor = FakeCursor()
    assert apply_migrations(cursor, [migration("0001_baseline")]) == ["0001_baseline"]
    assert "BEGIN" in cursor.operations
    assert "COMMIT" in cursor.operations
    assert cursor.operations.index("BEGIN") < cursor.operations.index("COMMIT")
    operation_count = len(cursor.operations)
    assert apply_migrations(cursor, [migration("0001_baseline")]) == []
    assert "BEGIN" not in cursor.operations[operation_count:]


def test_migration_rolls_back_on_failure():
    cursor = FakeCursor(fail_sql="BROKEN")
    with pytest.raises(RuntimeError, match="simulated"):
        apply_migrations(cursor, [migration("0001_baseline", "BROKEN")])
    assert "ROLLBACK" in cursor.operations
    assert "COMMIT" not in cursor.operations


def test_load_contract_enforces_latency_and_error_budgets():
    contract = LoadTestContract(samples=4, p95_limit_seconds=5, p99_limit_seconds=10)
    assert evaluate([1, 2, 3, 4], 0, contract)["status"] == "pass"
    result = evaluate([1, 2, 11], 1, contract)
    assert result["status"] == "fail"
    assert set(result["violations"]) == {"p95_latency", "p99_latency", "error_rate"}


def test_dr_contract_requires_isolated_restore_target():
    plan = DrPlan("p", "r", "cluster", "instance", "cluster", "restore", "", 900, 300)
    with pytest.raises(ValueError, match="different cluster"):
        plan.validate()


def test_dr_result_fails_when_recovery_was_not_verified(monkeypatch):
    plan = DrPlan("p", "r", "source", "primary", "source-dr-restore", "restore", "", 10, 5)
    monkeypatch.setenv("DR_RESULT_OPERATION", "pitr_restore")
    monkeypatch.setenv("DR_OPERATION_ID", "operation-123")
    monkeypatch.setenv("DR_MEASURED_RTO_SECONDS", "12")
    monkeypatch.setenv("DR_MEASURED_RPO_SECONDS", "1")
    monkeypatch.setenv("DR_RECOVERY_VERIFIED", "false")
    result = result_evidence(plan)
    assert result["status"] == "fail"
    assert set(result["violations"]) == {"rto", "recovery_verification"}


def test_names_cannot_prove_deployed_controls(monkeypatch):
    from setup import monitoring_inventory as inventory

    minimal = {"alert_policies": sorted(POLICIES), "log_metrics": sorted(LOG_METRICS)}
    assert inventory.check_resources(minimal, {key: [] for key in inventory.KINDS})


def test_disabling_log_metrics_removes_dependent_alerts():
    contract = ObservabilityContract(300, 0, 2000, 80, 70, False, False, False)
    required = contract.manifest()["required_alert_policies"]
    assert isinstance(required, list) and len(required) == 5
    assert contract.manifest()["required_log_metrics"] == []


def test_delivery_scripts_require_cloud_approval():
    load = Path("setup/load_test.py").read_text(encoding="utf-8")
    dr = Path("setup/dr_drill.sh").read_text(encoding="utf-8")
    monitoring = Path("setup/monitoring.sh").read_text(encoding="utf-8")
    assert 'require_cloud_approval(args.project, "load")' in load
    assert dr.count("require_cloud_approval") >= 3
    assert "require_cloud_approval" in monitoring
    assert "setup.monitoring_apply" in monitoring


def test_provider_environment_and_units_are_translated_once():
    deploy = Path("setup/deploy.sh").read_text(encoding="utf-8")
    assert deploy.count("ALLOYDB_USER=${APP_DB_USER}") == 1
    assert "APP_DB_USER=${APP_DB_USER}" in deploy
    assert "ALLOYDB_PASSWORD=${APP_DB_SECRET}:" in deploy
    assert "APP_DB_PASSWORD=${APP_DB_SECRET}:" in deploy
    for component in ("ASSISTANT", "TOOLBOX", "MIGRATION"):
        assert 'timeout="${' + component + '_TIMEOUT_SECONDS}s"' in deploy
    drill = Path("setup/dr_drill.sh").read_text(encoding="utf-8")
    for expected in (
        "HA_FAILOVER_APPROVED", "OUT_OF_PLACE_PITR_APPROVED", "DELETE_RESTORE_APPROVED",
    ):
        assert 'DR_OPERATION_ACK:-}" == "' + expected + '"' in drill


def test_delivery_settings_are_declared_in_template():
    template = Path(".env.example").read_text(encoding="utf-8")
    for name in (
        "LOAD_TEST_FIXTURE_EVENTS",
        "LOAD_TEST_MAX_BYTES_BILLED",
        "DR_RESTORE_CLUSTER",
        "DR_OPERATION_ACK",
        "MONITORING_ALLOYDB_CPU_THRESHOLD_PERCENT",
        "MONITORING_REQUIRE_NOTIFICATION_CHANNELS",
    ):
        assert f"{name}=" in template
    assert "ALLOYDB_ACTIVATION_POLICY=NEVER" in template
