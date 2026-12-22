from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from setup import cdc_reconcile, native_bigquery_setup
from setup.cdc_contract import build_contract
from setup.cdc_reconcile import evidence_sha256 as reconciliation_sha256
from setup.cdc_reconcile import verify as verify_reconciliation
from setup.evaluate_cdc_trigger import (
    Metrics,
    build_evidence,
    evidence_sha256,
    verify_evidence,
)


def environment() -> dict[str, str]:
    return {
        "DATASTREAM_SOURCE_SCHEMA": "public",
        "DATASTREAM_SOURCE_TABLE": "analytics_export_events",
        "DATASTREAM_PEERING_CIDR": "10.30.0.0/29",
        "DATASTREAM_DATA_FRESHNESS_SECONDS": "900",
        "DATASTREAM_PUBLICATION": "productivity_analytics_export",
        "DATASTREAM_REPLICATION_SLOT": "productivity_analytics_export_slot",
        "GOOGLE_CLOUD_PROJECT": "example-project",
        "BIGQUERY_DATASET": "productivity_analytics",
    }


def test_cdc_contract_is_single_table_sanitized_merge_mode():
    contract = build_contract(environment())
    schemas = contract["source"]["includeObjects"]["postgresqlSchemas"]
    assert schemas == [
        {"schema": "public", "postgresqlTables": [{"table": "analytics_export_events"}]}
    ]
    assert contract["destination"]["merge"] == {}
    rendered = str(contract)
    for forbidden in ("tenant_id", "subject_id", "title", "content", "embedding"):
        assert forbidden not in rendered
    rules = contract["rules"][0]["customizationRules"]
    assert rules[0]["bigqueryPartitioning"]["timeUnitPartition"]["column"] == "occurred_at"
    assert rules[1]["bigqueryClustering"]["columns"] == [
        "tenant_token", "subject_token", "event_type"
    ]


def test_cdc_contract_rejects_broader_source_scope():
    values = environment()
    values["DATASTREAM_SOURCE_TABLE"] = "activity_events"
    with pytest.raises(ValueError, match="restricted"):
        build_contract(values)


def test_cdc_evidence_is_threshold_bound_current_and_tamper_evident():
    now = datetime.now(UTC)
    evidence = build_evidence(Metrics(6, 8, 50, 3, 8, 7), measured_at=now)
    digest = evidence_sha256(evidence)
    verify_evidence(evidence, digest, now=now)
    evidence["metrics"]["p95_seconds"] = 1
    with pytest.raises(ValueError, match="checksum"):
        verify_evidence(evidence, digest, now=now)


def test_cdc_evidence_rejects_stale_or_healthy_measurements():
    now = datetime.now(UTC)
    stale = build_evidence(Metrics(6, 8, 50, 3, 8, 7), measured_at=now - timedelta(days=2))
    with pytest.raises(ValueError, match="stale"):
        verify_evidence(stale, evidence_sha256(stale), now=now)
    healthy = build_evidence(Metrics(1, 2, 20, 0, 2, 7), measured_at=now)
    with pytest.raises(ValueError, match="do not justify"):
        verify_evidence(healthy, evidence_sha256(healthy), now=now)


def test_native_tvf_uses_local_boundaries_and_counts_supported_events_only(monkeypatch):
    monkeypatch.setenv("DEFAULT_TIMEZONE", "America/New_York")
    sql = native_bigquery_setup.native_tvf_sql("test", "analytics", "events", "report", 730)
    assert "DATE(occurred_at, 'America/New_York')" in sql
    assert "'personal_v1:America/New_York' AS reporting_contract" in sql
    assert "occurred_at >= TIMESTAMP(p_start_date, 'America/New_York')" in sql
    assert "TIMESTAMP(DATE_ADD(p_end_date, INTERVAL 1 DAY), 'America/New_York')" in sql
    assert "INTERVAL 90 DAY" in sql
    assert "tenant_token = p_tenant_token" in sql and "subject_token = p_subject_token" in sql
    assert "AND NOT is_synthetic" in sql and "AND event_type IN (" in sql
    assert "completion_rate" not in sql
    monkeypatch.setenv("DEFAULT_TIMEZONE", "missing-zone")
    with pytest.raises(ValueError, match="IANA"):
        native_bigquery_setup.native_tvf_sql("test", "analytics", "events", "report", 730)


@pytest.fixture
def comparison(monkeypatch):
    for key, value in {
        "PHASE5_ACTIVE": "true", "ENABLE_BILLABLE_PHASE": "true",
        "BILLING_ACK": "I_ACKNOWLEDGE_GCP_CHARGES",
        "PHASE5_APPROVED_PROJECT": "test-project", "PHASE5_APPROVED_ACTION": "cdc-reconcile",
        "ENABLE_DATASTREAM": "true",
        "LOAD_TEST_SUBJECT_ID": str(uuid4()), "LOAD_TEST_TENANT_ID": str(uuid4()),
        "BIGQUERY_NATIVE_TABLE": "events", "CDC_ACCEPT_COUNTS_ONLY": "true",
    }.items():
        monkeypatch.setenv(key, value)
    start = datetime.now(UTC).date() - timedelta(days=4)
    end = start + timedelta(days=1)
    event = {
        "reporting_contract": "personal_v1:Asia/Kolkata",
        "period": start.isoformat(), "tasks_created": 1, "tasks_completed": 3,
        "notes_created": 0, "events_scheduled": 2,
    }
    cohort = {
        "total_tasks": 1, "completed_tasks": 0, "pending_tasks": 1,
        "in_progress_tasks": 0, "completion_rate": 0.0,
    }
    client = Mock()
    client.query.side_effect = [
        SimpleNamespace(result=Mock(return_value=[event | cohort])),
        SimpleNamespace(result=Mock(return_value=[event])),
    ]
    monkeypatch.setattr(cdc_reconcile.bigquery, "Client", lambda project: client)
    return cdc_reconcile.reconcile(start, end), client


def test_reconciliation_requires_a_current_nonempty_exact_match(comparison):
    payload, client = comparison
    assert payload["matched"] and payload["task_cohorts_compared"] is False
    assert payload["scope"] == "personal_daily_event_counts"
    assert payload["reporting_timezone"] == "Asia/Kolkata"
    assert client.query.call_count == 2
    for call in client.query.call_args_list:
        config = call.kwargs["job_config"]
        assert call.kwargs["job_retry"] is None
        assert config.use_query_cache is False
        assert int(config.job_timeout_ms) == 30000
        assert config.maximum_bytes_billed == 1073741824
    assert "@tenant_token, @subject_token" in client.query.call_args_list[-1].args[0]
    verify_reconciliation(payload, reconciliation_sha256(payload))
    payload["matched"] = False
    with pytest.raises(ValueError, match="checksum"):
        verify_reconciliation(payload, reconciliation_sha256({**payload, "matched": True}))


@pytest.mark.parametrize("changes", [
    {"schema_version": 1}, {"matched": False}, {"native_row_count": 0},
    {"native_row_count": True}, {"federated_row_count": 2},
    {"native_digest": None, "federated_digest": None}, {"native_digest": "a" * 64},
    {"task_cohorts_compared": True}, {"event_counts": []},
    {"measured_at": (datetime.now(UTC) - timedelta(days=2)).isoformat()},
])
def test_reconciliation_rejects_unsupported_scope_or_inexact_evidence(comparison, changes):
    payload, _ = comparison
    payload.update(changes)
    with pytest.raises(ValueError):
        verify_reconciliation(payload, reconciliation_sha256(payload))


def test_native_cutover_requires_opt_in_and_matching_scope(monkeypatch, comparison):
    payload, _ = comparison
    digest = reconciliation_sha256(payload)
    monkeypatch.delenv("CDC_ACCEPT_COUNTS_ONLY")
    with pytest.raises(ValueError, match="CDC_ACCEPT_COUNTS_ONLY"):
        verify_reconciliation(payload, digest)
    monkeypatch.setenv("CDC_ACCEPT_COUNTS_ONLY", "true")
    monkeypatch.setenv("LOAD_TEST_SUBJECT_ID", str(uuid4()))
    with pytest.raises(ValueError, match="scope"):
        verify_reconciliation(payload, digest)


@pytest.mark.parametrize("name,value", [
    ("ANALYTICS_SCAN_BYTES_PER_DAY", "536870913"),
    ("ANALYTICS_QUERY_TIMEOUT_SECONDS", "301"), ("ANALYTICS_MAX_BYTES_BILLED", "0"),
    ("BIGQUERY_NATIVE_TVF", "unsafe-name"), ("LOAD_TEST_SUBJECT_ID", "unverified"),
])
def test_invalid_comparison_never_submits_even_the_first_job(monkeypatch, name, value):
    monkeypatch.setenv("LOAD_TEST_SUBJECT_ID", str(uuid4()))
    monkeypatch.setenv("LOAD_TEST_TENANT_ID", str(uuid4()))
    monkeypatch.setenv("BIGQUERY_NATIVE_TABLE", "events")
    monkeypatch.setenv(name, value)
    refused = Mock(side_effect=AssertionError("unexpected provider I/O"))
    monkeypatch.setattr(cdc_reconcile.bigquery, "Client", refused)
    end = datetime.now(UTC).date()
    with pytest.raises(ValueError):
        cdc_reconcile.reconcile(end - timedelta(days=1), end)
    refused.assert_not_called()


def test_comparison_of_two_empty_sources_cannot_authorize_cutover(comparison):
    baseline, client = comparison
    client.query.side_effect = [SimpleNamespace(result=Mock(return_value=[])) for _ in range(2)]
    start = datetime.fromisoformat(baseline["start_date"]).date()
    empty = cdc_reconcile.reconcile(start, start + timedelta(days=1))
    assert empty["matched"] is False
    with pytest.raises(ValueError, match="non-empty"):
        verify_reconciliation(empty, reconciliation_sha256(empty))
    empty.update(matched=True, federated_row_count=1, native_row_count=1)
    with pytest.raises(ValueError, match="digest"):
        verify_reconciliation(empty, reconciliation_sha256(empty))


def test_changed_scan_allowance_invalidates_old_reconciliation(monkeypatch, comparison):
    payload, _ = comparison
    monkeypatch.setenv("ANALYTICS_SCAN_BYTES_PER_DAY", "100")
    with pytest.raises(ValueError, match="scope"):
        verify_reconciliation(payload, reconciliation_sha256(payload))
