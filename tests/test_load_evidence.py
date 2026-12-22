"""Exercise the real load entry point with synthetic personal aggregates only."""

import json
import math
import sys
from datetime import datetime
from threading import Barrier
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest

from setup import load_test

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
def configured(monkeypatch, tmp_path):
    report = tmp_path / "load.json"
    client = Mock()
    monkeypatch.setattr(load_test.bigquery, "Client", Mock(return_value=client))
    monkeypatch.setattr(sys, "argv", ["load_test", "--execute", "--evidence", str(report)])
    for name, value in {
        "PHASE5_ACTIVE": "true", "ENABLE_BILLABLE_PHASE": "true",
        "BILLING_ACK": "I_ACKNOWLEDGE_GCP_CHARGES",
        "PHASE5_APPROVED_PROJECT": "test-project", "PHASE5_APPROVED_ACTION": "load",
        "LOAD_TEST_CONCURRENCY": "2", "LOAD_TEST_SAMPLES": "2",
        "LOAD_TEST_RANGE_DAYS": "2", "LOAD_TEST_SUBJECT_ID": "synthetic-subject",
        "LOAD_TEST_TENANT_ID": "synthetic-tenant",
        # Bind both values to this fixture, including on a GitHub-hosted runner.
        "RELEASE_SHA": SYNTHETIC_SHA, "GITHUB_SHA": SYNTHETIC_SHA,
    }.items():
        monkeypatch.setenv(name, value)
    return client, report


def rows(count):
    return [{
        "reporting_contract": "personal_v1:Asia/Kolkata",
        "period": datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat(),
        "notes_created": count - 3, "tasks_completed": 1, "events_scheduled": 1,
        "tasks_created": 1, "total_tasks": 1, "completed_tasks": 1,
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
    assert "synthetic-" not in report.read_text()
    assert client.query.call_count == 2
    assert int(client.query.call_args.kwargs["job_config"].job_timeout_ms) == 60_000
    assert client.query.call_args.kwargs["job_retry"] is None
    client.close.assert_called_once()


@pytest.mark.parametrize("second", [rows(99), RuntimeError("sensitive-provider-error")])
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
    load_test.bigquery.Client.assert_not_called()
    assert not report.exists()


def test_over_budget_load_stops_before_client(configured, monkeypatch):
    monkeypatch.setenv("ANALYTICS_SCAN_BYTES_PER_DAY", "100000")
    monkeypatch.setenv("LOAD_TEST_MAX_BYTES_BILLED", "199999")
    with pytest.raises(ValueError, match="byte budget"):
        load_test.main()
    load_test.bigquery.Client.assert_not_called()
