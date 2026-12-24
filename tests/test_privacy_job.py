from __future__ import annotations

import json
import sys
import uuid
from unittest.mock import MagicMock

import pytest

from setup import privacy_job


def state_counts(**overrides):
    return {**dict.fromkeys(privacy_job.STATE_TABLES, 0), **overrides}


class FakeCursor:
    def __init__(self, batches, purges):
        self.batches = batches
        self.purges = iter(purges)
        self.last_sql = ""
        self.payloads: list[str] = []
        self.purge_calls = []
        self.export_calls = []
        self.state = [state_counts()]
        self.exported = None
        self.closed = False

    def execute(self, sql, parameters):
        self.last_sql = sql
        if "apply_activity_export_tokens" in sql:
            self.payloads.append(parameters[0])
        elif "rollup_and_purge_activity" in sql:
            self.purge_calls.append(parameters)
        elif "list_pending_analytics_export" in sql:
            self.export_calls.append(parameters)

    def close(self):
        self.closed = True

    def fetchall(self):
        return self.batches.pop(0) if self.batches else []

    def fetchone(self):
        if "purge_expired_state" in self.last_sql:
            return (self.state.pop(0),)
        if "apply_activity_export_tokens" in self.last_sql:
            if self.exported is not None:
                return (self.exported,)
            return (len(json.loads(self.payloads[-1])),)
        deleted = next(self.purges)
        if isinstance(deleted, Exception):
            raise deleted
        return (deleted,)


class FakeConnection:
    def __init__(self, batches, purges=()):
        self.cursor_instance = FakeCursor(batches, purges)
        self.commits = 0
        self.rollbacks = 0

    def cursor(self):
        return self.cursor_instance

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


@pytest.fixture
def retention_config(monkeypatch):
    monkeypatch.setenv("PRIVACY_BATCH_SIZE", "2")
    monkeypatch.setenv("PRIVACY_MAX_BATCHES", "2")
    monkeypatch.setenv("PRIVACY_RETENTION_DAYS", "90")
    monkeypatch.setenv("PSEUDONYMIZATION_KEY", "test-key-with-sufficient-entropy")


def test_retention_pseudonymizes_in_bounded_batches(retention_config):
    connection = FakeConnection(
        [[(1, "tenant-a", "subject-a"), (2, "tenant-a", "subject-b")], []],
        purges=[2, 1],
    )

    result = privacy_job.run_retention(connection)

    assert result == {
        "exported": 2, "purged": 3, "batches": 1,
        "expired_state": 0, "state_batches": 1, "state_limit_reached": 0,
    }
    assert connection.cursor_instance.purge_calls == [(90, 2), (90, 2)]
    assert connection.cursor_instance.export_calls == [(2, 90), (2, 90)]
    assert connection.commits == 5 and connection.cursor_instance.closed
    payload = json.loads(connection.cursor_instance.payloads[0])
    assert all(len(item["tenant_token"]) == 64 for item in payload)
    assert all(len(item["subject_token"]) == 64 for item in payload)
    assert "subject-a" not in connection.cursor_instance.payloads[0]


def test_purge_budget_leaves_work_for_the_next_run(retention_config):
    connection = FakeConnection([], purges=[2, 2, 1])
    assert privacy_job.run_retention(connection)["purged"] == 4
    assert connection.cursor_instance.purge_calls == [(90, 2), (90, 2)]
    assert connection.commits == 4


def test_state_sweep_budget_is_per_table_and_reports_pressure(retention_config):
    connection = FakeConnection([], purges=[0])
    connection.cursor_instance.state = [
        state_counts(chat_events=2), state_counts(quota_days=1, quota_receipts=2),
    ]
    result = privacy_job.run_retention(connection)
    assert result["expired_state"] == 5 and result["state_batches"] == 2
    assert result["state_limit_reached"] == 1 and connection.commits == 4


@pytest.mark.parametrize("invalid", [
    None, {}, {"chat_events": 0}, state_counts(unexpected=0), state_counts(chat_events=False),
    state_counts(chat_sessions=-1), state_counts(watch_inbox=3),
])
def test_malformed_state_counts_rollback_one_batch(retention_config, invalid):
    connection = FakeConnection([], purges=[1])
    connection.cursor_instance.state = [state_counts(chat_events=2), invalid]
    with pytest.raises(RuntimeError, match="invalid state cleanup result"):
        privacy_job.run_retention(connection)
    assert connection.rollbacks == 1 and connection.commits == 3


@pytest.mark.parametrize("count", [True, -1, 3, "1", 0.5])
def test_invalid_activity_counts_never_commit(retention_config, count):
    connection = FakeConnection([], purges=[count])
    with pytest.raises(RuntimeError, match="activity cleanup"):
        privacy_job.run_retention(connection)
    assert connection.rollbacks == 1 and connection.commits == 0


@pytest.mark.parametrize("selected,updated", [(3, 3), (1, True), (1, 2), (2, 1)])
def test_invalid_export_batches_rollback(retention_config, selected, updated):
    rows = [(i, "tenant", "subject") for i in range(1, selected + 1)]
    connection = FakeConnection([rows], purges=[0])
    connection.cursor_instance.exported = updated
    with pytest.raises(RuntimeError, match="export"):
        privacy_job.run_retention(connection)
    assert connection.rollbacks == 1 and connection.commits == 1


def test_partial_purge_stops_without_a_second_call(retention_config):
    connection = FakeConnection([], purges=[1])
    assert privacy_job.run_retention(connection)["purged"] == 1
    assert connection.cursor_instance.purge_calls == [(90, 2)]


def test_purge_error_rolls_back_only_current_batch(retention_config):
    connection = FakeConnection([], purges=[2, RuntimeError("aborted")])
    with pytest.raises(RuntimeError, match="aborted"):
        privacy_job.run_retention(connection)
    assert connection.commits == connection.rollbacks == 1
    assert connection.cursor_instance.closed
    assert not connection.cursor_instance.export_calls


def test_subject_tokens_are_tenant_scoped():
    key = "test-key"
    assert privacy_job.subject_token(key, "tenant-a", "subject") != (
        privacy_job.subject_token(key, "tenant-b", "subject")
    )


def test_retention_rejects_unbounded_configuration(monkeypatch):
    monkeypatch.setenv("PRIVACY_BATCH_SIZE", "10001")
    monkeypatch.setenv("PRIVACY_MAX_BATCHES", "2")
    monkeypatch.setenv("PRIVACY_RETENTION_DAYS", "90")
    monkeypatch.setenv("PSEUDONYMIZATION_KEY", "test-key")
    with pytest.raises(ValueError, match="PRIVACY_BATCH_SIZE"):
        privacy_job.run_retention(FakeConnection([]))


def test_erasure_failure_closes_both_cursors_and_records_only_a_safe_code():
    db, worker, failure = MagicMock(), MagicMock(), MagicMock()
    db.cursor.side_effect = [worker, failure]
    worker.execute.side_effect = RuntimeError("sensitive database detail")
    request = str(uuid.uuid4())
    with pytest.raises(RuntimeError, match="^subject erasure failed safely$"):
        privacy_job.run_erasure(db, request)
    worker.close.assert_called_once()
    db.rollback.assert_called_once()
    failure.execute.assert_called_once_with(
        "SELECT mark_erasure_request_failed(%s, %s)", (request, "execution_failed")
    )
    failure.close.assert_called_once()
    db.commit.assert_called_once()


def test_erasure_result_omits_request_identifier():
    request = str(uuid.uuid4())
    db = MagicMock()
    assert privacy_job.run_erasure(db, request) == {"status": "completed"}
    db.cursor.return_value.execute.assert_called_once_with(
        "SELECT erase_subject_data(%s)", (request,)
    )


@pytest.mark.parametrize("error,status", [(RuntimeError, "failed"), (TimeoutError, "timeout")])
def test_job_failure_exits_nonzero_without_sensitive_details(monkeypatch, capsys, error, status):
    request = str(uuid.uuid4())
    monkeypatch.setattr(sys, "argv", ["privacy_job", "erase", "--request-id", request])
    monkeypatch.setattr(privacy_job, "run", MagicMock(side_effect=error("private " + request)))
    with pytest.raises(SystemExit) as stop:
        privacy_job.main()
    captured = capsys.readouterr()
    assert stop.value.code == 1 and captured.err == ""
    assert json.loads(captured.out) == {"operation": "erase", "status": status}


def test_invalid_job_arguments_are_redacted(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["privacy_job", "private-input"])
    with pytest.raises(SystemExit) as stop:
        privacy_job.main()
    assert stop.value.code == 2 and "private-input" not in capsys.readouterr().err
