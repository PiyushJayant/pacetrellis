"""Create operations run as the real application role against a private, disposable DB."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

import pytest
import yaml
from test_release_postgres import OWNER, TENANT, connect, operational_database
from test_task_goal_postgres import key, scalar

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_HOST"), reason="requires disposable PostgreSQL"
)
TASK = {
    "title": "Learn SQL", "description": "Indexes", "priority": "high",
    "due_date": "2028-01-01", "due_at": "2027-12-31T23:30:00Z",
}
NOTE = {"title": "Private notes", "content": "Learn linear algebra", "tags": "math"}


@pytest.fixture
def db():
    with operational_database() as connection:
        yield connection


def payload(values):
    return {"key": key(), "args": values, "tenant_token": "a" * 64, "subject_token": "b" * 64}


def command(db, data, op="create_task", tenant=TENANT, owner=OWNER):
    db.cursor().execute("SET LOCAL ROLE productivity_app")
    result = scalar(
        db, "SELECT create_command(%s,%s,%s,%s::jsonb)", (tenant, owner, op, json.dumps(data))
    )
    db.commit()
    return result


def test_replay_conflicts_deletion_and_export_are_atomic(db):
    config = yaml.safe_load(Path("mcp_toolbox/tools.yaml").read_text(encoding="utf-8"))
    assert "create_command" in config["toolsets"]["private-runtime"]
    assert not scalar(
        db, "SELECT has_table_privilege('productivity_app','create_receipts','SELECT')"
    )
    task = payload(TASK)
    first = command(db, task)
    assert first == dict(operation="create_task", key=task["key"], id=first["id"], replayed=False)
    assert command(db, task) == dict(first, replayed=True)
    assert command(db, task | {"args": TASK | {"title": "New"}}) == {"error": "conflict"}
    assert command(db, task | {"args": NOTE}, "create_note") == {"error": "conflict"}
    assert scalar(db, "SELECT count(*) FROM tasks") == 1
    assert scalar(db, "SELECT count(*) FROM notes") == 0
    assert scalar(db, "SELECT count(*) FROM analytics_export_events") == 1
    assert scalar(db, "SELECT subject_token FROM analytics_export_events") == "b" * 64
    db.cursor().execute("DELETE FROM tasks")
    assert command(db, task) == dict(first, replayed=True)
    assert scalar(db, "SELECT count(*) FROM tasks") == 0

    note = payload(NOTE)
    saved = command(db, note, "create_note")
    assert saved["operation"] == "create_note" and saved["replayed"] is False
    assert scalar(db, "SELECT embedding FROM notes") == "test-vector"
    assert scalar(db, "SELECT count(*) FROM activity_events WHERE event_type='note_created'") == 1
    # A replay must not call the embedding provider again, even when unavailable.
    db.cursor().execute("DROP FUNCTION google_ml.embedding(text,text)")
    assert command(db, note, "create_note") == dict(saved, replayed=True)


def test_db_validates_both_operations_before_writing(db):
    task = payload(TASK)
    for extra in ({"owner_id": OWNER}, {"key": None}, {"tenant_token": None},
                  {"key": "bad"}, {"subject_token": "bad"}, {"args": []}):
        assert command(db, task | extra) == {"error": "invalid"}
    for args in (
        {}, dict(TASK, title=" "), dict(TASK, title="x" * 257), dict(TASK, due_at="today"),
        dict(TASK, priority="urgent"), dict(TASK, description="a" * 4097),
        dict(TASK, owner_id=OWNER), dict(TASK, description=1), dict(TASK, due_date="2026-13-01"),
    ):
        assert command(db, payload(args)) == {"error": "invalid"}
    for args in (
        {}, dict(NOTE, content=" "), dict(NOTE, tags="x" * 1025),
        dict(NOTE, content="x" * 65537), dict(NOTE, key=key()),
    ):
        assert command(db, payload(args), "create_note") == {"error": "invalid"}
    assert command(db, task, "create_event") == {"error": "invalid"}
    assert scalar(db, "SELECT count(*) FROM create_receipts") == 0
    assert scalar(db, "SELECT count(*) FROM activity_events") == 0


def test_keys_are_tenant_and_owner_bound_membership_checked_and_erased(db):
    learner, other = key(), key()
    cursor = db.cursor()
    cursor.execute(
        "SELECT * FROM provision_tenant_member(%s,%s,%s,'test','student','member')",
        (TENANT, OWNER, learner),
    )
    cursor.execute("INSERT INTO tenants(id,name) VALUES(%s,'other')", (other,))
    cursor.execute(
        "INSERT INTO tenant_memberships(tenant_id,subject_id,role) VALUES(%s,%s,'owner')",
        (other, learner),
    )
    data = payload(TASK)
    items = [
        command(db, data), command(db, data, owner=learner),
        command(db, data, tenant=other, owner=learner),
    ]
    assert len({r["id"] for r in items}) == 3 and all(not r["replayed"] for r in items)
    cursor.execute(
        "SELECT * FROM update_tenant_member_role(%s,%s,%s,'viewer')", (TENANT, OWNER, learner)
    )
    assert command(db, data, owner=learner) == {"error": "forbidden"}
    assert command(db, payload(TASK), owner=learner) == {"error": "forbidden"}
    request = scalar(
        db, "SELECT request_id FROM request_subject_erasure(%s,%s,%s)", (TENANT, OWNER, learner)
    )
    cursor.execute("SELECT erase_subject_data(%s)", (request,))
    assert scalar(db, "SELECT count(*) FROM create_receipts") == 2
    assert command(db, data, owner=learner) == {"error": "forbidden"}
    assert command(db, data, tenant=other, owner=learner) == dict(items[-1], replayed=True)


def test_concurrent_duplicate_requests_have_one_effect(db):
    database = scalar(db, "SELECT current_database()")
    start = Barrier(2, timeout=30)
    data = payload(TASK)

    def submit():
        with closing(connect(database)) as worker:
            worker.cursor().execute("SET LOCAL statement_timeout='10s'")
            start.wait()
            return command(worker, data)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(submit) for _ in range(2)]
        rows = [f.result() for f in results]
    assert rows[0]["id"] == rows[1]["id"]
    assert {r["replayed"] for r in rows} == {True, False}
    for table in ("tasks", "create_receipts", "activity_events", "analytics_export_events"):
        assert scalar(db, f"SELECT count(*) FROM {table}") == 1


def test_receipt_expiry_window_requires_reconciliation(db):
    data = payload(TASK)
    first = command(db, data)
    cursor = db.cursor()
    # Inside 720 hours: purge retains the receipt and retry returns the original ID.
    cursor.execute("UPDATE create_receipts SET created_at=now()-interval '719 hours 59 minutes'")
    cursor.execute("SET LOCAL ROLE productivity_privacy")
    cursor.execute("SELECT purge_expired_state(100)")
    db.commit()
    assert scalar(db, "SELECT count(*) FROM create_receipts") == 1
    assert command(db, data) == dict(first, replayed=True)
    assert scalar(db, "SELECT count(*) FROM tasks") == 1

    # Past 720 hours: purge drops the receipt while preserving source tasks.
    # Blindly resubmitting the same key now creates a second row, so clients must reconcile.
    cursor.execute("UPDATE create_receipts SET created_at=now()-interval '720 hours 1 minute'")
    cursor.execute("SET LOCAL ROLE productivity_privacy")
    cursor.execute("SELECT purge_expired_state(100)")
    db.commit()
    assert scalar(db, "SELECT count(*) FROM create_receipts") == 0
    assert scalar(db, "SELECT count(*) FROM tasks") == 1
    second = command(db, data)
    assert second["replayed"] is False and second["id"] != first["id"]
    assert scalar(db, "SELECT count(*) FROM tasks") == 2

    # Full membership revocation denies replay without leaking the prior ID.
    learner = key()
    cursor.execute(
        "SELECT * FROM provision_tenant_member(%s,%s,%s,'test','revoked','member')",
        (TENANT, OWNER, learner),
    )
    learner_req = payload(TASK)
    created = command(db, learner_req, owner=learner)
    assert created["replayed"] is False
    cursor.execute("SELECT * FROM revoke_tenant_member(%s,%s,%s)", (TENANT, OWNER, learner))
    db.commit()
    assert command(db, learner_req, owner=learner) == {"error": "forbidden"}
