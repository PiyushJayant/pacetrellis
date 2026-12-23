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


def test_study_slot_rejects_invalid_proposals_and_rechecks_zone(db, start):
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
    command(db, "memory_save", dict(SAVE, value="10:00-15:00"))
    fresh = booking(db, "propose", offer)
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


@pytest.mark.parametrize("change", [
    None, "title", "status", "version", "deadline", "work_hours", "timezone",
])
def test_study_slot_binds_live_goal_task_deadline_and_confirmed_hours(db, start, change):
    # Each case starts with a new proposal. Even reverting a task edit would
    # permanently advance its calendar revision and mask subsequent checks.
    lesson = task(db)
    deadline = start + timedelta(minutes=45)
    goal = call(db, "create", dict(plan(lesson), key=key(), deadline=deadline.isoformat()))
    study = {"goal_id": goal["goal_id"], "version": goal["version"], "task_id": lesson}
    offer = slot(start, study=study)
    proposal = booking(db, "propose", offer)
    assert proposal["study"] == study and proposal["state"] == "pending"
    if change == "work_hours":
        command(db, "memory_save", dict(SAVE, value="10:00-15:00"))
    elif change == "timezone":
        command(db, "memory_save", dict(SAVE, topic="timezone", value="Asia/Kolkata"))
    elif change:
        db.cursor().execute({
            "title": "UPDATE tasks SET title='Changed'",
            "status": "UPDATE tasks SET status='done'",
            "version": "UPDATE task_goals SET version=version+1",
            "deadline": "UPDATE task_goals SET deadline=deadline+interval '1 day'",
        }[change])
    result = booking(db, "approve", approval(proposal))
    if change is None:
        assert result["state"] == "approved"
        assert scalar(db, "SELECT count(*) FROM events") == 1
    else:
        assert result == CONFLICT
        assert scalar(db, "SELECT count(*) FROM events") == 0
    if change == "work_hours":
        assert booking(db, "propose", offer)["booking_id"] != proposal["booking_id"]


def test_legacy_zone_resolution_is_explicit_scoped_and_replayable(db, start):
    events(db, start + timedelta(hours=4), 45)
    old = scalar(db, "SELECT id FROM events")
    assert not scalar(
        db, "SELECT has_function_privilege('productivity_app',"
        "'learning_snapshot_command(uuid,uuid,text,jsonb)','EXECUTE')",
    )
    assert booking(db, "propose", slot(start)) == CONFLICT
    legacy = booking(db, "legacy", {})
    assert legacy["next_before_id"] is None
    assert legacy["events"][0]["event_id"] == old
    member = key()
    db.cursor().execute(
        "SELECT * FROM provision_tenant_member(%s,%s,%s,'test','learner','member')",
        (TENANT, OWNER, member),
    )
    assert booking(db, "legacy", {}, owner=member)["events"] == []
    request = dict(event_id=old, version=legacy["events"][0]["version"],
                   start=(start+timedelta(hours=4)).isoformat(),
                   timezone="UTC", confirmation="CONFIRM_TIMEZONE")
    assert booking(db, "resolve", request, owner=member) == ABSENT
    for change in ({"confirmation": "yes"}, {"timezone": "Unknown/Zone"}, {"start": "bad"}):
        assert booking(db, "resolve", request | change) == INVALID
    assert booking(db, "resolve", dict(request, start=start.isoformat())) == CONFLICT
    result = booking(db, "resolve", request)
    assert result == {"event_id": old, "resolved": True}
    assert booking(db, "resolve", request) == result
    assert booking(db, "legacy", {})["events"] == []
    assert booking(db, "propose", slot(start))["state"] == "pending"


def test_dst_gap_and_fold_require_an_actual_offset(db):
    for wall, offset in (("2030-03-10T02:30:00", None), ("2030-11-03T01:30:00", "-05:00")):
        event_id = scalar(db, "INSERT INTO events(tenant_id,created_by_subject_id,title,date,time) "
                          "VALUES(%s,%s,'Study',%s,%s) RETURNING id",
                          (TENANT, OWNER, wall[:10], wall[11:]))
        current = booking(db, "legacy", {})["events"][0]
        assert current["event_id"] == event_id
        request = dict(event_id=event_id, version=current["version"], timezone="America/New_York",
                       confirmation="CONFIRM_TIMEZONE", start=wall)
        assert booking(db, "resolve", request) == INVALID
        assert booking(db, "resolve", dict(request, start=wall+"+01:00")) == CONFLICT
        if offset:
            assert booking(db, "resolve", dict(request, start=wall+offset))["resolved"]
            assert booking(db, "resolve", dict(request, start=wall+"-04:00")) == CONFLICT
        else:
            for guess in ("-04:00", "-05:00"):
                assert booking(db, "resolve", dict(request, start=wall+guess)) == CONFLICT
    assert scalar(db, "SELECT count(*) FROM events WHERE starts_at IS NOT NULL") == 1


def test_undoing_a_task_edit_cannot_revive_stale_consent(db, start):
    lesson = task(db)
    goal = call(db, "create", dict(plan(lesson), key=key(), deadline=start.isoformat()))
    db.cursor().execute("UPDATE task_goals SET deadline=deadline+interval '1 hour'")
    study = dict(goal_id=goal["goal_id"], version=goal["version"], task_id=lesson)
    offer = slot(start, study=study)
    old = booking(db, "propose", offer)
    db.cursor().execute("UPDATE tasks SET status='done'")
    db.cursor().execute("UPDATE tasks SET status='pending'")
    assert booking(db, "approve", approval(old)) == CONFLICT
    fresh = booking(db, "propose", offer)
    assert fresh["booking_id"] != old["booking_id"]
    assert booking(db, "approve", approval(fresh))["state"] == "approved"


def test_legacy_keyset_and_exact_proposal_validity_window(db, start):
    events(db, start - timedelta(days=60), 20, count=21)
    first = booking(db, "legacy", {})
    assert len(first["events"]) == 20
    assert first["next_before_id"] == first["events"][-1]["event_id"]
    last = booking(db, "legacy", {"before_id": first["next_before_id"]})
    assert len(last["events"]) == 1 and last["next_before_id"] is None
    assert last["events"][0]["event_id"] < first["next_before_id"]
    before = scalar(db, "SELECT clock_timestamp()")
    proposal = booking(db, "propose", slot(start))
    expiry = datetime.fromisoformat(proposal["expires_at"])
    after = scalar(db, "SELECT clock_timestamp()")
    assert before <= expiry - timedelta(minutes=5) <= after
    db.cursor().execute("UPDATE calendar_bookings SET expires_at=clock_timestamp()")
    assert booking(db, "approve", approval(proposal)) == {"error": "expired"}
    assert booking(db, "propose", slot(start))["booking_id"] != proposal["booking_id"]


@pytest.mark.parametrize("change", [
    "title='Other event'", "duration_minutes=120", "description='Changed description'",
])
def test_stale_zone_confirmation_cannot_authorize_changed_or_restored_facts(db, start, change):
    events(db, start + timedelta(hours=4), 45)
    before, = booking(db, "legacy", {})["events"]
    request = dict(event_id=before["event_id"], version=before["version"],
                   start=before["wall_time"] + "Z", timezone="UTC", confirmation="CONFIRM_TIMEZONE")
    db.cursor().execute(f"UPDATE events SET {change}")
    assert booking(db, "resolve", request) == CONFLICT
    db.cursor().execute(
        "UPDATE events SET duration_minutes=%s, title=%s, description='private details'",
        (before["duration_minutes"], before["title"]),
    )
    assert booking(db, "resolve", request) == CONFLICT
    current, = booking(db, "legacy", {})["events"]
    assert current["version"] > before["version"]
    fresh = dict(request, version=current["version"])
    for value in (None, True, -1, 0, "3", 1.1):
        assert booking(db, "resolve", dict(fresh, version=value)) == INVALID
    approved = booking(db, "resolve", fresh)
    assert approved == {"resolved": True, "event_id": before["event_id"]}
    assert booking(db, "resolve", fresh) == approved
    db.cursor().execute("UPDATE events SET title='Different title'")
    assert booking(db, "resolve", fresh) == CONFLICT


def test_competing_legacy_decisions_choose_only_one_occurrence(db):
    database = scalar(db, "SELECT current_database()")
    db.cursor().execute(
        "INSERT INTO events(tenant_id,created_by_subject_id,title,date,time) "
        "VALUES(%s,%s,'Review','2030-11-03','01:30')", (TENANT, OWNER),
    )
    event, = booking(db, "legacy", {})["events"]
    race = Barrier(2, timeout=15)

    def confirm(offset):
        request = {
            "event_id": event["event_id"], "version": event["version"],
            "start": event["wall_time"] + offset, "timezone": "America/New_York",
            "confirmation": "CONFIRM_TIMEZONE",
        }
        with closing(connect(database)) as worker:
            race.wait()
            return request, booking(worker, "resolve", request)

    with ThreadPoolExecutor(max_workers=2) as workers:
        outcomes = list(workers.map(confirm, ["-04:00", "-05:00"]))
    assert sum(result == CONFLICT for _, result in outcomes) == 1
    winner, = [request for request, reply in outcomes if reply.get("resolved") is True]
    assert booking(db, "resolve", winner)["resolved"]
    assert scalar(db, "SELECT starts_at FROM events") == datetime.fromisoformat(winner["start"])


def test_competing_booking_approve_vs_decline_and_cross_tenant_legacy_isolation(db, start):
    database = scalar(db, "SELECT current_database()")
    proposal = booking(db, "propose", slot(start))
    yes_payload = approval(proposal)
    no_payload = {"booking_id": proposal["booking_id"], "key": key(), "confirmation": "DECLINE"}
    race = Barrier(2, timeout=20)

    def decide(verb, data):
        with closing(connect(database)) as worker:
            worker.cursor().execute("SET LOCAL statement_timeout='10s'")
            race.wait()
            return booking(worker, verb, data)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_yes = pool.submit(decide, "approve", yes_payload)
        f_no = pool.submit(decide, "decline", no_payload)
        outcomes = [f_yes.result(), f_no.result()]
    assert outcomes.count(CONFLICT) == 1
    winner, = [item for item in outcomes if "state" in item]
    expected_events = 1 if winner["state"] == "approved" else 0
    assert scalar(db, "SELECT count(*) FROM events") == expected_events

    # Same OWNER subject in a second tenant cannot see or resolve TENANT's legacy events.
    events(db, start + timedelta(hours=3), 30)
    legacy_row, = booking(db, "legacy", {})["events"]
    other_tenant = key()
    db.cursor().execute("INSERT INTO tenants(id,name) VALUES (%s,'second')", (other_tenant,))
    db.cursor().execute(
        "INSERT INTO tenant_memberships(tenant_id,subject_id,role) VALUES (%s,%s,'owner')",
        (other_tenant, OWNER),
    )
    db.commit()
    assert booking(db, "legacy", {}, tenant=other_tenant)["events"] == []
    resolve_req = {
        "event_id": legacy_row["event_id"],
        "version": legacy_row["version"],
        "start": legacy_row["wall_time"] + "Z",
        "timezone": "UTC",
        "confirmation": "CONFIRM_TIMEZONE",
    }
    assert booking(db, "resolve", resolve_req, tenant=other_tenant) == ABSENT
    assert booking(db, "legacy", {})["events"][0]["event_id"] == legacy_row["event_id"]
