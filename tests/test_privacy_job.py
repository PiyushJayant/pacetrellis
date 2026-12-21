from __future__ import annotations

import json

import pytest

from setup import privacy_job


class FakeCursor:
    def __init__(self, batches, purges):
        self.batches = batches
        self.purges = iter(purges)
        self.last_sql = ""
        self.payloads: list[str] = []
        self.purge_calls = []
        self.export_calls = []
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
        if "apply_activity_export_tokens" in self.last_sql:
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

    assert result == {"exported": 2, "purged": 3, "batches": 1}
    assert connection.cursor_instance.purge_calls == [(90, 2), (90, 2)]
    assert connection.cursor_instance.export_calls == [(2, 90), (2, 90)]
    assert connection.commits == 4 and connection.cursor_instance.closed
    payload = json.loads(connection.cursor_instance.payloads[0])
    assert all(len(item["tenant_token"]) == 64 for item in payload)
    assert all(len(item["subject_token"]) == 64 for item in payload)
    assert "subject-a" not in connection.cursor_instance.payloads[0]


def test_purge_budget_leaves_work_for_the_next_run(retention_config):
    connection = FakeConnection([], purges=[2, 2, 1])
    assert privacy_job.run_retention(connection)["purged"] == 4
    assert connection.cursor_instance.purge_calls == [(90, 2), (90, 2)]
    assert connection.commits == 3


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
