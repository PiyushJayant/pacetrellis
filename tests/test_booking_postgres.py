"""Calendar proposals and decisions through the private application SQL entry point."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from threading import Barrier

import pg8000.dbapi
import pytest
from test_learning_postgres import events, inputs
from test_memory_postgres import SAVE, command
from test_release_postgres import OWNER, TENANT, connect, operational_database
from test_task_goal_postgres import call, key, plan, scalar, task

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_HOST"), reason="requires disposable PostgreSQL"
)
INVALID = {"error": "invalid"}
CONFLICT = {"error": "conflict"}
ABSENT = {"error": "not_found"}
EMPTY = {"bookings": []}


@pytest.fixture
def db():
    with operational_database() as connection:
        yield connection


@pytest.fixture
def start(db):
    now = scalar(db, "SELECT clock_timestamp()").astimezone(UTC)
    return (now + timedelta(days=1)).replace(hour=11, minute=0, second=0, microsecond=0)


def booking(db, op, params, *, owner=OWNER, tenant=TENANT):
    db.cursor().execute("SET LOCAL ROLE productivity_app")
    result = scalar(
        db, "SELECT learning_command(%s,%s,%s,%s::jsonb)",
        (tenant, owner, "learning_booking_" + op, json.dumps(params)),
    )
    db.commit()
    return result


def slot(start, **fields):
    return {
        "title": "Learn SQL", "description": "", "duration_minutes": 45,
        "start": start.isoformat(), "timezone": "UTC", **fields,
    }


def approval(proposal):
    return {
        "booking_id": proposal["booking_id"], "key": key(), "confirmation": "BOOK_EVENT",
        "tenant_token": "a" * 64, "subject_token": "b" * 64,
    }


def test_exact_consent_deduplication_atomic_replay_and_zone_preservation(db, start):
    offer = slot(start, timezone="Asia/Kolkata", description="private notes")
    proposal = booking(db, "propose", offer)
    assert proposal == dict(
        offer, booking_id=proposal["booking_id"], state="pending",
        event_id=None, study=None, expires_at=proposal["expires_at"],
    )
    remaining = datetime.fromisoformat(proposal["expires_at"]) - scalar(db, "SELECT now()")
    assert timedelta(minutes=4) < remaining <= timedelta(minutes=5)
    assert booking(db, "propose", offer) == proposal
    assert booking(db, "list", {}) == {"bookings": [proposal]}
    consent = approval(proposal)
    for bad in (
        dict(consent, confirmation="APPROVE"), dict(consent, title="Changed"),
        dict(consent, tenant_token="x" * 64), dict(consent, subject_token=None),
        {k: v for k, v in consent.items() if k != "subject_token"},
    ):
        assert booking(db, "approve", bad) == INVALID
    assert scalar(db, "SELECT count(*) FROM events") == 0
    result = booking(db, "approve", consent)
    assert result == dict(proposal, state="approved", event_id=result["event_id"])
    assert result["event_id"] > 0 and booking(db, "list", {}) == EMPTY
    assert booking(db, "approve", dict(consent, key=key())) == CONFLICT
    assert booking(db, "approve", consent) == result
    assert scalar(db, "SELECT count(*) FROM events") == 1
    assert scalar(db, "SELECT count(*) FROM analytics_export_events") == 1
    assert scalar(db, "SELECT event_timezone FROM events") == "Asia/Kolkata"
    assert scalar(db, "SELECT date+time FROM events") == start.replace(tzinfo=None) + timedelta(
        hours=5, minutes=30
    )
    with pytest.raises(pg8000.dbapi.DatabaseError):
        db.cursor().execute("UPDATE events SET starts_at=starts_at+interval '1 hour', "
                            "time=time+interval '1 hour'")
    db.rollback()
    command(db, "memory_save", dict(SAVE, topic="timezone", value="America/New_York"))
    goal = call(db, "create", dict(
        plan(task(db)), key=key(), deadline=(start + timedelta(minutes=30)).isoformat(),
    ))
    assert inputs(db, goal)["busy"] == [
        {"start": start.isoformat(), "end": (start + timedelta(minutes=45)).isoformat()}
    ]
    facts = scalar(db, "SELECT review_facts(g,now(),'calendar') FROM task_goals g")
    assert facts == {"events": 1, "deadline_conflicts": 1}
    db.cursor().execute("DELETE FROM events")
    db.cursor().execute("UPDATE calendar_bookings SET expires_at=now()-interval '1 day'")
    assert booking(db, "approve", consent)["event_id"] == result["event_id"]
    assert scalar(db, "SELECT count(*) FROM events") == 0


def test_strict_payloads_expiration_cap_and_decline(db, start):
    offer = slot(start)
    for bad in (
        dict(offer, tenant_id=TENANT), dict(offer, title=" \t"), dict(offer, title="x" * 181),
        dict(offer, description="x" * 1001), dict(offer, duration_minutes=1441),
        dict(offer, duration_minutes=0), dict(offer, duration_minutes=2.5),
        dict(offer, start=start.replace(tzinfo=None).isoformat()),
        dict(offer, timezone="Unknown/Zone"), dict(offer, study=None),
        dict(offer, study={"goal_id": key(), "version": True, "task_id": 1}),
        {k: v for k, v in offer.items() if k != "description"},
    ):
        assert booking(db, "propose", bad) == INVALID
    assert booking(db, "propose", slot(start-timedelta(days=3))) == CONFLICT
    assert booking(db, "list", {"owner": OWNER}) == INVALID
    proposals = [booking(db, "propose", dict(offer, title=f"item-{i}")) for i in range(50)]
    assert booking(db, "list", {}) == {"bookings": proposals}
    assert booking(db, "propose", offer) == CONFLICT
    no = {"booking_id": proposals[0]["booking_id"], "key": key(), "confirmation": "DECLINE"}
    assert booking(db, "decline", dict(no, confirmation="BOOK_EVENT")) == INVALID
    assert booking(db, "decline", no) == dict(proposals[0], state="declined")
    assert booking(db, "decline", no) == dict(proposals[0], state="declined")
    assert booking(db, "approve", approval(proposals[0])) == CONFLICT
    assert booking(db, "approve", dict(approval(proposals[1]), key=no["key"])) == CONFLICT
    db.cursor().execute("UPDATE calendar_bookings SET expires_at=now()-interval '1 second'")
    assert booking(db, "approve", approval(proposals[1])) == {"error": "expired"}
    assert booking(db, "list", {}) == EMPTY
    assert scalar(db, "SELECT count(*) FROM events") == 0


def test_owner_and_tenant_isolation_revocation_and_erasure(db, start):
    member, other = key(), key()
    cursor = db.cursor()
    cursor.execute(
        "SELECT * FROM provision_tenant_member(%s,%s,%s,'test','student','member')",
        (TENANT, OWNER, member),
    )
    cursor.execute("INSERT INTO tenants(id,name) VALUES (%s,'other')", (other,))
    cursor.execute("INSERT INTO tenant_memberships(tenant_id,subject_id,role) "
                   "VALUES (%s,%s,'member')", (other, member))
    assert not scalar(db, "SELECT has_table_privilege('productivity_app',"
                          "'calendar_bookings','SELECT')")
    assert not scalar(db, "SELECT has_function_privilege('productivity_app',"
                          "'booking_command(uuid,uuid,text,jsonb)','EXECUTE')")
    proposal = booking(db, "propose", slot(start), owner=member)
    consent = approval(proposal)
    assert booking(db, "list", {}) == EMPTY
    assert booking(db, "approve", consent) == ABSENT
    assert booking(db, "approve", consent, tenant=other, owner=member) == ABSENT
    cursor.execute("SELECT * FROM revoke_tenant_member(%s,%s,%s)", (TENANT, OWNER, member))
    assert booking(db, "approve", consent, owner=member) == {"error": "forbidden"}
    cursor.execute(
        "SELECT * FROM provision_tenant_member(%s,%s,%s,'test','student','member')",
        (TENANT, OWNER, member),
    )
    assert booking(db, "approve", consent, owner=member) == ABSENT
    assert booking(db, "propose", slot(start), owner=member)["state"] == "pending"
    cursor.execute("DELETE FROM tenant_memberships WHERE tenant_id=%s AND subject_id=%s",
                   (TENANT, member))
    assert scalar(db, "SELECT count(*) FROM calendar_bookings") == 0
    assert scalar(db, "SELECT count(*) FROM calendar_revisions") == 0


def test_calendar_fence_survives_insert_delete_and_checks_boundaries(db, start):
    database = scalar(db, "SELECT current_database()")
    initial = booking(db, "propose", slot(start))
    consent = approval(initial)
    events(db, start + timedelta(days=2), 30)
    # A concurrent application connection must wait for the manual writer.
    # Its old snapshot cannot authorize a new event while that write is open.
    with closing(connect(database)) as worker:
        worker.cursor().execute("SET LOCAL lock_timeout='250ms'")
        with pytest.raises(pg8000.dbapi.DatabaseError) as blocked:
            booking(worker, "approve", consent)
        assert blocked.value.args[0]["C"] == "55P03"
        worker.rollback()
    db.cursor().execute("DELETE FROM events")
    db.commit()
    assert booking(db, "approve", consent) == CONFLICT
    events(db, start - timedelta(minutes=30), 30)
    events(db, start + timedelta(minutes=45), 30)
    # These two fixtures have known UTC provenance. Unknown legacy zones
    # require a separate owner decision before any adjacent interval is safe.
    db.cursor().execute(
        "UPDATE events SET starts_at=(date+time) AT TIME ZONE 'UTC',event_timezone='UTC'"
    )
    assert booking(db, "propose", slot(start, duration_minutes=46)) == CONFLICT
    assert booking(db, "propose", slot(start - timedelta(minutes=1))) == CONFLICT
    fresh = booking(db, "propose", slot(start))
    assert fresh["booking_id"] != initial["booking_id"]
    assert booking(db, "approve", approval(fresh))["state"] == "approved"
    assert booking(db, "propose", slot(start)) == CONFLICT


def test_concurrent_consent_serializes_conflicting_proposals_and_retries(db, start):
    database = scalar(db, "SELECT current_database()")
    first = approval(booking(db, "propose", slot(start)))
    second = approval(booking(db, "propose", slot(start, title="Different event")))
    ready = Barrier(3, timeout=20)

    def approve(consent):
        with closing(connect(database)) as worker:
            worker.cursor().execute("SET LOCAL statement_timeout='10s'")
            ready.wait()
            return booking(worker, "approve", consent)

    with ThreadPoolExecutor(max_workers=3) as pool:
        a, replay, b = pool.map(approve, [first, first, second])
    assert a == replay
    assert [a, b].count(CONFLICT) == 1
    assert [a.get("state"), b.get("state")].count("approved") == 1
    assert scalar(db, "SELECT count(*) FROM events") == 1
    assert scalar(db, "SELECT count(*) FROM analytics_export_events") == 1


def test_study_slot_binds_live_goal_task_deadline_and_confirmed_hours(db, start):
    lesson, outside = task(db), task(db)
    deadline = start + timedelta(minutes=45)
    goal = call(db, "create", dict(plan(lesson), key=key(), deadline=deadline.isoformat()))
    study = {"goal_id": goal["goal_id"], "version": goal["version"], "task_id": lesson}
    offer = slot(start, study=study)
    for bad in (
        dict(offer, study=dict(study, task_id=outside)), dict(offer, duration_minutes=46),
        dict(offer, title="Fake title"), dict(offer, timezone="Asia/Kolkata"),
        dict(offer, study=dict(study, version=2)), slot(start.replace(hour=8), study=study),
    ):
        assert booking(db, "propose", bad) == CONFLICT
    proposal = booking(db, "propose", offer)
    assert proposal["study"] == study and proposal["state"] == "pending"
    consent = approval(proposal)
    for change, undo in (
        ("UPDATE tasks SET title='Changed'", "UPDATE tasks SET title='Learn SQL'"),
        ("UPDATE tasks SET status='done'", "UPDATE tasks SET status='pending'"),
        ("UPDATE task_goals SET version=2", "UPDATE task_goals SET version=1"),
        ("UPDATE task_goals SET deadline=deadline+interval '1 day'",
         "UPDATE task_goals SET deadline=deadline-interval '1 day'"),
    ):
        db.cursor().execute(change)
        assert booking(db, "approve", consent) == CONFLICT
        db.cursor().execute(undo)
    command(db, "memory_save", dict(SAVE, value="10:00-15:00"))
    assert booking(db, "approve", consent) == CONFLICT
    fresh = booking(db, "propose", offer)
    assert fresh["booking_id"] != proposal["booking_id"]
    command(db, "memory_save", dict(SAVE, topic="timezone", value="Asia/Kolkata"))
    assert booking(db, "approve", approval(fresh)) == CONFLICT
    assert scalar(db, "SELECT count(*) FROM events") == 0
    assert booking(db, "propose", offer) == CONFLICT
    command(db, "memory_save", dict(
        SAVE, value="09:00-18:00", version=scalar(
            db, "SELECT version FROM scoped_memories WHERE topic='work_hours'"
        ),
    ))
    local = booking(db, "propose", dict(offer, timezone="Asia/Kolkata"))
    assert booking(db, "approve", approval(local))["state"] == "approved"
    assert scalar(db, "SELECT count(*) FROM events") == 1
    assert scalar(db, "SELECT count(*) FROM tasks WHERE status='done'") == 0
