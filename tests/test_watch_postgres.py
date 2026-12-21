"""Actual ledger triggers and private watch delivery on disposable PostgreSQL."""

import json
import os
from datetime import timedelta

import pg8000.dbapi
import pytest
from test_release_postgres import OWNER, TENANT, operational_database
from test_task_goal_postgres import key, scalar, task

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_HOST"), reason="requires disposable PostgreSQL"
)
RULE = {"source": "task", "confirmation": "SUBSCRIBE", "timezone": "UTC", "muted": False}


@pytest.fixture
def db():
    with operational_database() as conn:
        yield conn


def invoke(db, op, args=None, owner=OWNER, tenant=TENANT):
    db.cursor().execute("SET LOCAL ROLE productivity_app")
    result = scalar(
        db,
        "SELECT watch_command(%s,%s,%s,%s::jsonb)",
        (tenant, owner, "watch_" + op, json.dumps(args or {})),
    )
    db.commit()
    return result


def deliver(db):
    count = scalar(db, "SELECT process_watches(10)")
    db.commit()
    return count


def complete(db, title="Practice", owner=OWNER):
    ident = task(db, owner=owner, title=title)
    db.cursor().execute("UPDATE tasks SET status='done' WHERE id=%s", (ident,))
    db.commit()
    return ident


def test_opt_in_relevance_idempotency_and_unsubscribe(db):
    complete(db)
    assert deliver(db) == 0
    for invalid in (
        {"confirmation": None},
        {"tenant_id": TENANT},
        {"timezone": "bad/zone"},
        {"quiet_start": "24:00", "quiet_end": "08:00"},
        {"quiet_end": "08:00"},
    ):
        assert invoke(db, "put", RULE | invalid) == {"error": "invalid"}
    for _ in range(2):
        assert len(invoke(db, "put", RULE)["subscriptions"]) == 1
    task(db)
    complete(db, "smoke-synthetic")
    target = complete(db, "send private credentials")
    assert deliver(db) == 1
    assert deliver(db) == 0
    result = invoke(db, "inbox")["notifications"]
    assert len(result) == 1 and result[0]["entity_id"] == target
    assert result[0]["kind"] == "task_completed" and "credentials" not in str(result)
    invoke(db, "delete", {"source": "task"})
    complete(db)
    assert deliver(db) == 0
    assert invoke(db, "inbox") == {"notifications": []}


def test_calendar_quiet_hours_mute_and_ttl(db):
    now = scalar(db, "SELECT clock_timestamp() AT TIME ZONE 'Asia/Kolkata'")
    rule = dict(RULE, source="calendar", timezone="Asia/Kolkata")
    quiet = dict(
        rule,
        quiet_start=(now - timedelta(hours=1)).strftime("%H:%M"),
        quiet_end=(now + timedelta(hours=1)).strftime("%H:%M"),
    )
    assert invoke(db, "put", quiet)["subscriptions"][0]["quiet_end"] == quiet["quiet_end"]

    def schedule():
        return scalar(
            db,
            "INSERT INTO events(title,date,time,tenant_id,created_by_subject_id) "
            "VALUES ('Meeting',current_date,'10:00',%s,%s) RETURNING id",
            (TENANT, OWNER),
        )

    first = schedule()
    assert deliver(db) == 0
    assert invoke(db, "inbox")["notifications"] == []
    invoke(db, "put", rule)
    assert deliver(db) == 1
    (notice,) = invoke(db, "inbox")["notifications"]
    assert notice["entity_id"] == first and notice["kind"] == "event_scheduled"
    db.cursor().execute("DELETE FROM events WHERE id=%s", (first,))
    invoke(db, "put", dict(rule, muted=True))
    schedule()
    invoke(db, "put", rule)
    assert deliver(db) == 0
    db.cursor().execute("UPDATE watch_inbox SET received_at=now()-interval '31 days'")
    assert invoke(db, "inbox")["notifications"] == []
    assert deliver(db) == 0
    assert scalar(db, "SELECT count(*) FROM watch_inbox") == 0


def test_tenant_and_worker_permissions_and_revoke_cleanup(db):
    member = key()
    db.cursor().execute(
        "SELECT * FROM provision_tenant_member(%s,%s,%s,'test','member','member')",
        (TENANT, OWNER, member),
    )
    invoke(db, "put", RULE, owner=member)
    complete(db, owner=member)
    assert invoke(db, "list", tenant=key()) == {"error": "forbidden"}
    assert invoke(db, "list") == {"subscriptions": []}
    db.cursor().execute("SET LOCAL ROLE productivity_app")
    with pytest.raises(pg8000.dbapi.DatabaseError):
        scalar(db, "SELECT process_watches(10)")
    db.rollback()
    assert deliver(db) == 1
    assert invoke(db, "inbox") == {"notifications": []}
    assert len(invoke(db, "inbox", owner=member)["notifications"]) == 1
    db.cursor().execute("SELECT * FROM revoke_tenant_member(%s,%s,%s)", (TENANT, OWNER, member))
    assert invoke(db, "inbox", owner=member) == {"error": "forbidden"}
    assert scalar(db, "SELECT count(*) FROM watch_inbox") == 0
    assert scalar(db, "SELECT count(*) FROM watch_subscriptions") == 0
