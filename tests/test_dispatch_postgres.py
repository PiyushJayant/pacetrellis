"""Exercise scheduler discovery and at-least-once delivery on disposable PostgreSQL."""

import json
import os
from pathlib import Path
from uuid import UUID

import pg8000.dbapi
import pytest
import yaml
from test_release_postgres import OWNER, TENANT, operational_database
from test_task_goal_postgres import call, key, plan, scalar, task
from test_workflow_postgres import definition, workflow

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_HOST"), reason="requires disposable PostgreSQL"
)
MANIFEST = yaml.safe_load(
    (Path(__file__).resolve().parents[1] / "mcp_toolbox/dispatch.yaml").read_text(encoding="utf-8")
)
DISPATCH_SQL = (
    MANIFEST["tools"]["dispatch_command"]["statement"].replace("$1", "%s").replace("$2", "%s")
)


@pytest.fixture
def db():
    with operational_database() as conn:
        yield conn


def dispatch(conn, operation, payload):
    conn.cursor().execute("SET LOCAL ROLE productivity_dispatch")
    result = scalar(conn, DISPATCH_SQL, (operation, json.dumps(payload)))
    conn.commit()
    return json.loads(result)


def test_dispatch_group_has_only_its_private_entry_point(db):
    assert not scalar(db, "SELECT rolcanlogin FROM pg_roles WHERE rolname='productivity_dispatch'")
    for role, sql in (
        ("productivity_app", "SELECT dispatch_command('scan','{\"limit\":1}')"),
        ("productivity_dispatch", "SELECT dispatch_task_command('scan','{\"limit\":1}')"),
        ("productivity_dispatch", "SELECT runtime_command(NULL,NULL,'session_list','{}')"),
        ("productivity_dispatch", "SELECT * FROM dispatch_jobs"),
        ("productivity_dispatch", "SELECT * FROM tasks"),
    ):
        db.cursor().execute(f"SET LOCAL ROLE {role}")
        with pytest.raises(pg8000.dbapi.DatabaseError) as denied:
            db.cursor().execute(sql)
        assert denied.value.args[0]["C"] == "42501"
        db.rollback()
    assert scan(db) == []


def scan(conn, limit=20):
    jobs = dispatch(conn, "scan", {"limit": limit})["jobs"]
    assert len(jobs) <= limit
    for job in jobs:
        assert set(job) == {"job_id"}
        assert str(UUID(job["job_id"])) == job["job_id"]
    return jobs


def target(conn, *ids, owner=OWNER):
    goal = call(conn, "create", dict(plan(*ids), key=key()), owner=owner)
    return {"goal_id": goal["goal_id"]}


def test_scan_bounds_recovery_and_out_of_order_delivery(db):
    goals = [target(db, task(db)) for _ in range(3)]
    first, second = scan(db, 2)
    last, = scan(db, 2)
    assert len({job["job_id"] for job in [first, second, last]}) == 3
    assert scan(db) == []

    # Simulate a queue timeout after the scanner committed an opaque envelope.
    db.cursor().execute(
        "UPDATE dispatch_jobs SET available_at=now()-interval '1 second' WHERE job_id=%s",
        (last["job_id"],),
    )
    db.commit()
    assert scan(db) == [last]
    linked = str(scalar(db, "SELECT goal_id FROM dispatch_jobs WHERE job_id=%s", (last["job_id"],)))
    assert dispatch(db, "work", last)["status"] == "completed"
    assert dispatch(db, "work", last)["status"] == "duplicate"
    for goal in goals:
        snapshot = call(db, "get", goal)
        assert snapshot["checks_used"] == (1 if goal["goal_id"] == linked else 0)
        assert snapshot["notifications"] == []


def test_task_changes_wake_only_active_work_and_completion_stops_dispatch(db):
    lesson, quiz = task(db), task(db)
    goal = target(db, lesson, quiz)
    initial, = scan(db)
    assert dispatch(db, "work", initial)["status"] == "completed"
    assert scan(db) == []

    for step in (lesson, quiz):
        db.cursor().execute("UPDATE tasks SET status='done' WHERE id=%s", (step,))
        db.commit()
        job, = scan(db)
        assert dispatch(db, "work", job)["status"] == "completed"
        assert dispatch(db, "work", job)["status"] == "duplicate"
        assert scan(db) == []
    snapshot = call(db, "get", goal)
    assert snapshot["state"] == "completed"
    assert snapshot["next_check_at"] is None
    assert [n["kind"] for n in snapshot["notifications"]] == ["completed", "progress"]
    db.cursor().execute("UPDATE tasks SET status='pending' WHERE id=%s", (quiz,))
    db.commit()
    assert scan(db) == []


def test_pause_and_revocation_fence_queued_jobs(db):
    member = key()
    db.cursor().execute(
        "SELECT * FROM provision_tenant_member(%s,%s,%s,'test','delegate','member')",
        (TENANT, OWNER, member),
    )
    paused = target(db, task(db))
    first, = scan(db)
    call(db, "pause", dict(paused, key=key(), version=1))
    assert dispatch(db, "work", first)["status"] == "stale"
    assert call(db, "get", paused)["checks_used"] == 0

    revoked = target(db, task(db, member), owner=member)
    second, = scan(db)
    db.cursor().execute("SELECT * FROM revoke_tenant_member(%s,%s,%s)", (TENANT, OWNER, member))
    db.commit()
    assert dispatch(db, "work", second)["status"] in {"stale", "denied"}
    assert scalar(
        db, "SELECT checks_used FROM task_goals WHERE goal_id=%s", (revoked["goal_id"],)
    ) == 0
    assert scan(db) == []


def test_one_delivery_advances_one_dependency_batch(db):
    lesson, quiz = task(db), task(db)
    graph = definition(db, {lesson: [], quiz: [lesson]})
    run = workflow(db, "start", graph)
    db.cursor().execute("UPDATE tasks SET status='done' WHERE id=%s", (lesson,))
    db.commit()
    job, = scan(db)
    assert dispatch(db, "work", job)["status"] == "completed"
    assert dispatch(db, "work", job)["status"] == "duplicate"
    snapshot = workflow(db, "get", {"run_id": run["run_id"]})
    assert snapshot["batches_used"] == 1
    assert [s["state"] for s in snapshot["steps"]] == ["completed", "pending"]
    assert call(db, "get", {"goal_id": graph["goal_id"]})["done_ids"] == [lesson]


def test_completed_task_facts_do_not_skip_a_dependent_batch(db):
    lesson, quiz = task(db), task(db)
    graph = definition(db, {lesson: [], quiz: [lesson]})
    run = workflow(db, "start", graph)
    db.cursor().execute("UPDATE tasks SET status='done'")
    db.commit()
    first, = scan(db)
    assert dispatch(db, "work", first)["status"] == "completed"
    handle = {"run_id": run["run_id"]}
    assert workflow(db, "get", handle)["state"] == "active"
    second, = scan(db)
    assert dispatch(db, "work", second)["status"] == "completed"
    result = workflow(db, "get", handle)
    assert result["state"] == "completed" and result["batches_used"] == 2
    assert scan(db) == []
