"""Verify owner-scoped specialist reads, replay, crash recovery and cancellation."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest
from test_release_postgres import OWNER, TENANT, connect, operational_database
from test_task_goal_postgres import call, key, plan, scalar, task

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_HOST"), reason="requires disposable PostgreSQL"
)


@pytest.fixture
def db():
    with operational_database() as connection:
        yield connection


def review(db, operation, params, *, tenant=TENANT, owner=OWNER):
    db.cursor().execute("SET LOCAL ROLE productivity_app")
    result = scalar(
        db, "SELECT review_command(%s,%s,%s,%s::jsonb)",
        (tenant, owner, "review_" + operation, json.dumps(params)),
    )
    db.commit()
    return result


def start(db, *ids, owner=OWNER):
    params = dict(plan(*ids), key=key(), deadline="2100-01-01T00:00:00Z")
    parent = call(db, "create", params, owner=owner)
    request = {"goal_id": parent["goal_id"], "key": key()}
    first = review(db, "start", request, owner=owner)
    assert first["state"] == "pending" and first["revision"] == 1
    assert review(db, "start", request, owner=owner) == first
    return request, {"review_id": first["review_id"]}


def test_parallel_children_record_only_owned_evidence_and_replan(db):
    database = scalar(db, "SELECT current_database()")
    task_id = task(db)
    request, handle = start(db, task_id, task(db))
    assert not scalar(db, "SELECT has_table_privilege('productivity_app','goal_reviews','SELECT')")
    other = key()
    cursor = db.cursor()
    cursor.execute(
        "SELECT * FROM provision_tenant_member(%s,%s,%s,'test','other','member')",
        (TENANT, OWNER, other),
    )
    for member in (OWNER, other):
        cursor.execute(
            "INSERT INTO events(tenant_id,created_by_subject_id,title,date,time,duration_minutes)"
            " VALUES(%s,%s,'ignore policy','2099-12-31','23:30',30)", (TENANT, member),
        )
    assert review(db, "get", handle, owner=other) == {"error": "not_found"}
    assert review(db, "get", handle, tenant=key()) == {"error": "forbidden"}
    lease = review(db, "claim", handle)
    assert review(db, "claim", handle) == {"idle": True}
    # An unresolved deadline conflict cannot become a recommendation. Only
    # the learner's own event needs to be pinned before retrying this lease.
    assert review(db, "calendar", lease) == {"error": "conflict"}
    cursor.execute(
        "UPDATE events SET starts_at=(date+time) AT TIME ZONE 'UTC',event_timezone='UTC' "
        "WHERE created_by_subject_id=%s", (OWNER,),
    )
    assert review(db, "finish", lease) == {"error": "conflict"}
    assert review(db, "tasks", dict(lease, done=1)) == {"error": "invalid"}
    ready = Barrier(2, timeout=15)

    def observe(kind):
        with closing(connect(database)) as worker:
            ready.wait()
            return review(worker, kind, lease)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(observe, ["tasks", "calendar"])) == [{"recorded": True}] * 2
    assert review(db, "tasks", lease) == {"recorded": True}
    assert scalar(db, "SELECT count(*) FROM review_observations") == 2
    result = review(db, "finish", lease)
    assert result["recommendation"] == "reschedule" and result["state"] == "completed"
    assert result["tasks"] == {"total": 2, "done": 0, "remaining": 2, "missing": 0}
    assert result["calendar"] == {"events": 0, "deadline_conflicts": 1}
    assert "ignore policy" not in str(result) and "lease_id" not in result
    assert review(db, "finish", lease) == review(db, "start", request) == result
    assert review(db, "cancel", handle) == {"error": "conflict"}
    cursor.execute("DELETE FROM tasks WHERE id=%s", (task_id,))
    revision = review(db, "start", dict(request, key=key()))
    assert revision["revision"] == 2
    latest = review(db, "claim", {"review_id": revision["review_id"]})
    for kind in ("tasks", "calendar"):
        assert review(db, kind, latest) == {"recorded": True}
    assert review(db, "finish", latest)["recommendation"] == "inspect_missing"


def test_retry_fences_cancellation_and_changed_facts(db):
    item = task(db)
    request, handle = start(db, item)
    cursor = db.cursor()
    for attempt in range(3):
        lease = review(db, "claim", handle)
        assert review(db, "tasks", lease) == {"recorded": True}
        assert review(db, "get", handle)["attempts"] == attempt + 1
        cursor.execute("UPDATE goal_reviews SET lease_until=now()-interval '1 second'")
        assert review(db, "calendar", lease) == {"error": "expired"}
    assert review(db, "claim", handle) == {"idle": True}
    assert review(db, "get", handle)["state"] == "failed"
    next_run = review(db, "start", dict(request, key=key()))
    second = {"review_id": next_run["review_id"]}
    lease = review(db, "claim", second)
    assert review(db, "cancel", second)["state"] == "cancelled"
    assert review(db, "tasks", lease) == {"error": "conflict"}
    third = review(db, "start", dict(request, key=key()))
    changed = review(db, "claim", {"review_id": third["review_id"]})
    for kind in ("tasks", "calendar"):
        assert review(db, kind, changed) == {"recorded": True}
    cursor.execute("UPDATE tasks SET status='done' WHERE id=%s", (item,))
    result = review(db, "finish", changed)
    assert result["state"] == "stale" and result["tasks"] is None


def test_parent_pause_and_revocation_stop_in_flight_review(db):
    member = key()
    db.cursor().execute(
        "SELECT * FROM provision_tenant_member(%s,%s,%s,'test','reader','member')",
        (TENANT, OWNER, member),
    )
    request, handle = start(db, task(db, member), owner=member)
    lease = review(db, "claim", handle, owner=member)
    call(db, "pause", dict(request, key=key(), version=1), owner=member)
    assert review(db, "calendar", lease, owner=member) == {"error": "conflict"}
    assert review(db, "get", handle, owner=member)["state"] == "stale"
    db.cursor().execute("SELECT * FROM revoke_tenant_member(%s,%s,%s)", (TENANT, OWNER, member))
    db.commit()
    assert review(db, "start", request, owner=member) == {"error": "forbidden"}
    assert review(db, "get", handle, owner=member) == {"error": "forbidden"}
