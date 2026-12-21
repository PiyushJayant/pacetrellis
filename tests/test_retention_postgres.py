"""Real retention batches, membership-linked ledger rows and CDC cascades."""

import os
from contextlib import closing

import pytest
from test_membership_postgres import rejected
from test_release_postgres import OWNER, TENANT, connect, operational_database

from setup.privacy_job import run_retention

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_HOST"), reason="requires disposable PostgreSQL"
)

PURGE = "SELECT rollup_and_purge_activity(%s, %s)"
PENDING = "SELECT * FROM list_pending_analytics_export(%s, %s)"
NO_EXPIRED_STATE = {"expired_state": 0, "state_batches": 1, "state_limit_reached": 0}


def seed(cursor, count):
    cursor.execute(
        """INSERT INTO activity_events(
          tenant_id, subject_id, entity_type, entity_id, event_type, topic_id, occurred_at
        )
        SELECT %s, %s, 'note', n, 'note_created', 'learning', '2022-01-01T23:30:00Z'
        FROM generate_series(1, %s::integer) n""",
        (TENANT, OWNER, count),
    )


def test_job_resumes_same_day_without_exporting_expired_backlog(monkeypatch):
    monkeypatch.setenv("PRIVACY_BATCH_SIZE", "2")
    monkeypatch.setenv("PRIVACY_MAX_BATCHES", "1")
    monkeypatch.setenv("PRIVACY_RETENTION_DAYS", "90")
    monkeypatch.setenv("PSEUDONYMIZATION_KEY", "test-key-with-sufficient-entropy")
    with operational_database() as connection:
        cursor = connection.cursor()
        cursor.execute("SET TIME ZONE 'Asia/Kolkata'")
        seed(cursor, 5)
        cursor.execute("UPDATE activity_events SET is_synthetic = true WHERE entity_id = 3")
        cursor.execute("UPDATE activity_events SET occurred_at = now() WHERE entity_id = 5")
        cursor.execute(
            """UPDATE activity_events SET tenant_token = repeat('a', 64),
               subject_token = repeat('b', 64) WHERE entity_id = 1"""
        )
        cursor.execute("SELECT count(*) FROM analytics_export_events")
        assert cursor.fetchone()[0] == 1
        cursor.execute("SET ROLE productivity_privacy")
        connection.commit()

        assert run_retention(connection) == dict(NO_EXPIRED_STATE, purged=2, exported=1, batches=1)
        cursor.execute("RESET ROLE")
        cursor.execute(
            """SELECT entity_id FROM activity_events e JOIN analytics_export_events x
               ON x.event_id = e.id"""
        )
        assert [row[0] for row in cursor.fetchall()] == [5]
        cursor.execute("SELECT count(*) FROM activity_events")
        assert cursor.fetchone()[0] == 3
        cursor.execute("SET ROLE productivity_privacy")
        assert run_retention(connection) == dict(NO_EXPIRED_STATE, purged=2, exported=0, batches=0)
        assert run_retention(connection) == dict(NO_EXPIRED_STATE, purged=0, exported=0, batches=0)
        cursor.execute("RESET ROLE")
        cursor.execute(
            """SELECT tenant_id::text, activity_date::text, topic_id, event_type, event_count
               FROM daily_activity_aggregates"""
        )
        assert [tuple(row) for row in cursor.fetchall()] == [
            (TENANT, "2022-01-01", "learning", "note_created", 3)
        ]
        cursor.execute("SELECT entity_id FROM activity_events")
        assert [row[0] for row in cursor.fetchall()] == [5]


def test_locked_rows_and_rolled_back_purges_remain_eligible():
    with operational_database() as first:
        held = first.cursor()
        seed(held, 3)
        held.execute("SELECT current_database()")
        database = held.fetchone()[0]
        first.commit()
        held.execute("SELECT id FROM activity_events WHERE entity_id = 1 FOR UPDATE")
        with closing(connect(database)) as second:
            worker = second.cursor()
            worker.execute("SET LOCAL ROLE productivity_privacy")
            worker.execute("SET LOCAL lock_timeout = '1s'")
            worker.execute(PURGE, (90, 3))
            assert worker.fetchone()[0] == 2
            second.commit()
        first.rollback()
        held.execute("SET LOCAL ROLE productivity_privacy")
        held.execute(PURGE, (90, 3))
        assert held.fetchone()[0] == 1
        first.rollback()
        held.execute("SELECT event_count FROM daily_activity_aggregates")
        assert held.fetchone()[0] == 2
        held.execute("SET LOCAL ROLE productivity_privacy")
        held.execute(PURGE, (90, 3))
        assert held.fetchone()[0] == 1
        held.execute("RESET ROLE")
        held.execute("SELECT event_count FROM daily_activity_aggregates")
        assert held.fetchone()[0] == 3


def test_legacy_entry_point_permissions_and_bounds():
    with operational_database() as connection:
        cursor = connection.cursor()
        seed(cursor, 1001)
        cursor.execute("SET LOCAL ROLE productivity_app")
        rejected(cursor, PURGE, (90, 10))
        rejected(cursor, PENDING, (10, 90))
        cursor.execute("SET LOCAL ROLE productivity_privacy")
        rejected(cursor, "SELECT * FROM activity_events", ())
        for days, limit in ((None, 1), (1, None), (0, 1), (3651, 1), (1, 0), (1, 10001)):
            rejected(cursor, PURGE, (days, limit), "22023")
            rejected(cursor, PENDING, (limit, days), "22023")
        cursor.execute("SELECT rollup_and_purge_activity(90)")
        assert cursor.fetchone()[0] == 1000
        cursor.execute("SELECT rollup_and_purge_activity(90)")
        assert cursor.fetchone()[0] == 1
