"""Exercise the real load entry point with synthetic personal aggregates only."""

import hashlib
import json
import math
import os
import sys
from datetime import UTC, datetime, timedelta
from threading import Barrier
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest
from google.cloud import bigquery

from setup import candidate_probe, load_inventory, load_test

SUBJECT = "55555555-5555-4555-8555-555555555555"
TENANT = "44444444-4444-4444-8444-444444444444"
RUN = "33333333-3333-4333-8333-333333333333"

SYNTHETIC_SHA = "b" * 40


@pytest.mark.parametrize("value", [math.nan, math.inf, -1, 0, True])
def test_invalid_sample_is_not_latency_evidence(value):
    with pytest.raises(ValueError):
        load_test.evaluate([value], 0, load_test.LoadTestContract(samples=1))


def test_incomplete_samples_and_nearest_rank_percentiles():
    contract = load_test.LoadTestContract(samples=100, max_error_rate_percent=100)
    assert load_test.evaluate([], 100, contract)["status"] == "fail"
    assert load_test.evaluate([0.1], 0, contract)["status"] == "fail"
    result = load_test.evaluate([i / 100 for i in range(100, 0, -1)], 0, contract)
    assert result["p95_seconds"] == 0.95 and result["p99_seconds"] == 0.99
    assert result["status"] == "pass"
    with pytest.raises(ValueError):
        load_test.LoadTestContract(p99_limit_seconds=math.inf).validate()


@pytest.fixture
def configured(approved_operation, monkeypatch, tmp_path):
    report = tmp_path / "load.json"
    client = Mock()
    monkeypatch.setattr(bigquery, "Client", Mock(return_value=client))
    monkeypatch.setattr(sys, "argv", ["load_test", "--execute", "--evidence", str(report)])
    for name, value in {
        "CLOUD_OPERATION_ACTIVE": "true", "ENABLE_BILLABLE_OPERATIONS": "true",
        "BILLING_ACK": "I_ACKNOWLEDGE_GCP_CHARGES",
        "CLOUD_APPROVED_PROJECT": "test-project", "CLOUD_APPROVED_ACTION": "load",
        "LOAD_TEST_CONCURRENCY": "2", "LOAD_TEST_SAMPLES": "2",
        "LOAD_TEST_RANGE_DAYS": "2", "LOAD_TEST_SUBJECT_ID": SUBJECT,
        "LOAD_TEST_TENANT_ID": TENANT,
        # Bind both values to this fixture, including on a GitHub-hosted runner.
        "RELEASE_SHA": SYNTHETIC_SHA, "GITHUB_SHA": SYNTHETIC_SHA,
    }.items():
        monkeypatch.setenv(name, value)
    end = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    start = end - timedelta(days=1)
    plan = load_inventory.fixture_plan(RUN, TENANT, SUBJECT, start, end, 1_000_000)
    seed = json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()
    data = dict(
        schema_version=1, evidence_type="base_table_inventory",
        generated_at=datetime.now(UTC).isoformat(),
        project="test-project", region="us-central1", timezone="Asia/Kolkata",
        release_sha=SYNTHETIC_SHA,
        plan=plan, observed=plan["expected"], seed_sha256=hashlib.sha256(seed).hexdigest(),
        isolated_owner=True, before_rows=0,
    )
    inventory = tmp_path / "seed.json"
    inventory.write_bytes(json.dumps(data).encode())
    monkeypatch.setenv("LOAD_INVENTORY_PATH", str(inventory))
    monkeypatch.setenv("LOAD_INVENTORY_SHA256", hashlib.sha256(inventory.read_bytes()).hexdigest())
    return client, report


def rows(count):
    return [{
        "reporting_contract": "personal_v1:Asia/Kolkata",
        "period": datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat(),
        "notes_created": count - 750_000, "tasks_completed": 250_000, "events_scheduled": 250_000,
        "tasks_created": 250_000, "total_tasks": 250_000, "completed_tasks": 250_000,
        "pending_tasks": 0, "in_progress_tasks": 0, "completion_rate": 1.0,
    }]


@pytest.mark.parametrize("size", [1_000_000, 999_999, 1_000_001])
def test_only_exact_observed_fixture_can_pass(configured, size):
    client, report = configured
    both = Barrier(2, timeout=5)

    def sample(**kwargs):
        both.wait()
        return rows(size)

    client.query.return_value.result.side_effect = sample
    if size == 1_000_000:
        load_test.main()
    else:
        with pytest.raises(SystemExit, match="1"):
            load_test.main()
    data = json.loads(report.read_text())
    assert data["fixture_events_observed"] == size
    assert data["fixture_size_verified"] is (size == 1_000_000)
    assert (data["status"] == "pass") is data["fixture_size_verified"]
    assert data["peak_concurrency"] == 2 and data["elapsed_seconds"] > 0
    assert data["release_sha"] == SYNTHETIC_SHA
    assert all(key not in report.read_text() for key in (SUBJECT, TENANT, RUN))
    assert client.query.call_count == 2
    assert int(client.query.call_args.kwargs["job_config"].job_timeout_ms) == 60_000
    assert client.query.call_args.kwargs["job_retry"] is None
    client.close.assert_called_once()


@pytest.mark.parametrize("second", [rows(999_999), RuntimeError("sensitive-provider-error")])
def test_drift_or_failed_query_cannot_pass(configured, second):
    client, report = configured
    client.query.return_value.result.side_effect = [rows(1_000_000), second]
    with pytest.raises(SystemExit, match="1"):
        load_test.main()
    data = json.loads(report.read_text())
    assert "sensitive-provider-error" not in report.read_text()
    assert data["status"] == "fail"
    assert data["samples_failed"] == int(isinstance(second, Exception))
    if not data["samples_failed"]:
        assert data["fixture_size_verified"] is False
        assert data["fixture_events_observed"] is None


def test_mismatched_github_sha_stops_before_client(configured, monkeypatch):
    _, report = configured
    monkeypatch.setenv("GITHUB_SHA", "a" * 40)
    with pytest.raises(ValueError, match="Invalid load release binding"):
        load_test.main()
    bigquery.Client.assert_not_called()
    assert not report.exists()


def test_over_budget_load_stops_before_client(configured, monkeypatch):
    monkeypatch.setenv("ANALYTICS_SCAN_BYTES_PER_DAY", "100000")
    monkeypatch.setenv("LOAD_TEST_MAX_BYTES_BILLED", "199999")
    with pytest.raises(ValueError, match="byte budget"):
        load_test.main()
    bigquery.Client.assert_not_called()


@pytest.mark.parametrize("key,value", [
    ("project", "wrong"), ("before_rows", False), ("isolated_owner", False),
    ("seed_sha256", "c" * 64), ("observed", {}), ("release_sha", "c" * 40),
    ("generated_at", "2000-01-01T00:00:00Z"),
])
def test_inventory_required_before_query(configured, tmp_path, monkeypatch, key, value):
    path = tmp_path / "seed.json"
    record = json.loads(path.read_bytes())
    record[key] = value
    path.write_bytes(json.dumps(record).encode())
    monkeypatch.setenv("LOAD_INVENTORY_SHA256", hashlib.sha256(path.read_bytes()).hexdigest())
    with pytest.raises(ValueError):
        load_test.main()
    bigquery.Client.assert_not_called()


def test_equal_total_different_event_types_fail(configured):
    client, report = configured
    wrong = rows(1_000_000)
    wrong[0].update(events_scheduled=250_001, notes_created=249_999)
    client.query.return_value.result.return_value = wrong
    with pytest.raises(SystemExit):
        load_test.main()
    assert not json.loads(report.read_bytes())["fixture_size_verified"]


@pytest.mark.parametrize("mode", ["existing", "checkout", "race", "abbreviation"])
def test_load_evidence_must_be_reserved_before_any_query(configured, monkeypatch, mode):
    _, report = configured
    if mode == "existing":
        report.write_bytes(b"original")
    elif mode == "checkout":
        monkeypatch.setattr(candidate_probe, "ROOT", report.parent)
    elif mode == "race":
        original = candidate_probe._destination

        def claim_file(path, name):
            safe = original(path, name)
            safe.write_bytes(b"original")
            return safe

        monkeypatch.setattr(candidate_probe, "_destination", claim_file)
    else:
        monkeypatch.setattr(sys, "argv", ["load_test", "--ex", "--evidence", str(report)])
    with pytest.raises(SystemExit if mode == "abbreviation" else ValueError):
        load_test.main()
    bigquery.Client.assert_not_called()
    if mode in {"existing", "race"}:
        assert report.read_bytes() == b"original"
    else:
        assert not report.exists()


def test_load_report_is_private_and_empty_before_queries(configured):
    client, report = configured

    def sample(**kwargs):
        assert report.read_bytes() == b""
        if os.name == "posix":
            assert report.stat().st_mode & 0o777 == 0o600
        return rows(1_000_000)

    client.query.return_value.result.side_effect = sample
    load_test.main()
    assert json.loads(report.read_bytes())["status"] == "pass"
