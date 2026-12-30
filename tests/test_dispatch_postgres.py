"""Exercise scheduler discovery and at-least-once delivery on disposable PostgreSQL."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from pathlib import Path
from threading import Barrier
from uuid import UUID

import pg8000.dbapi
import pytest
import yaml
from test_release_postgres import OWNER, TENANT, connect
from test_task_goals_postgres import call, key, plan, scalar, task
from test_workflows_postgres import definition, expire, finish, workflow

pytestmark = pytest.mark.postgres
MANIFEST = yaml.safe_load(
    (Path(__file__).resolve().parents[1] / "mcp_toolbox/dispatch.yaml").read_text(encoding="utf-8")
)
DISPATCH_SQL = (
    MANIFEST["tools"]["dispatch_command"]["statement"].replace("$1", "%s").replace("$2", "%s")
)


def dispatch(conn, operation, payload):
    conn.cursor().execute("SET LOCAL ROLE pacetrellis_dispatch")
    result = scalar(conn, DISPATCH_SQL, (operation, json.dumps(payload)))
    conn.commit()
    return json.loads(result)


def test_dispatch_group_has_only_its_private_entry_point(db):
    assert not scalar(db, "SELECT rolcanlogin FROM pg_roles WHERE rolname='pacetrellis_dispatch'")
    for role, sql in (
        ("pacetrellis_app", "SELECT dispatch_command('scan','{\"limit\":1}')"),
        ("pacetrellis_dispatch", "SELECT dispatch_task_command('scan','{\"limit\":1}')"),
        ("pacetrellis_dispatch", "SELECT workflow_dispatch_deferred(gen_random_uuid())"),
        ("pacetrellis_dispatch", "SELECT runtime_command(NULL,NULL,'session_list','{}')"),
        ("pacetrellis_dispatch", "SELECT * FROM dispatch_jobs"),
        ("pacetrellis_dispatch", "SELECT * FROM tasks"),
        ("pacetrellis_dispatch", "SELECT quota_command(NULL,NULL,'quota_reserve','{}')"),
        ("pacetrellis_dispatch", "SELECT invitation_command('accept','{}')"),
        ("pacetrellis_dispatch", "SELECT create_command(NULL,NULL,'create_batch','{}')"),
        ("pacetrellis_dispatch", "SELECT learning_command(NULL,NULL,'learning_inputs','{}')"),
        ("pacetrellis_dispatch", "SELECT task_goal_command(NULL,NULL,'approve','{}')"),
        ("pacetrellis_dispatch", "SELECT workflow_command(NULL,NULL,'workflow_start','{}')"),
        ("pacetrellis_dispatch", "SELECT action_command(NULL,NULL,'action_approve','{}')"),
        ("pacetrellis_dispatch", "SELECT watch_command(NULL,NULL,'watch_put','{}')"),
        ("pacetrellis_dispatch", "SELECT skill_command(NULL,NULL,'skill_launch','{}')"),
        ("pacetrellis_dispatch", "UPDATE tasks SET status='done' WHERE false"),
        ("pacetrellis_dispatch", "SELECT purge_expired_state(1)"),
        ("pacetrellis_app", "SELECT purge_expired_state(1)"),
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
    workflow_run_id = scalar(
        db, "SELECT workflow_id AS workflow_run_id FROM dispatch_jobs WHERE job_id=%s",
        (job["job_id"],),
    )
    assert str(workflow_run_id) == run["run_id"]
    target(db, task(db))
    scan(db)
    cursor = db.cursor()
    cursor.execute(Path("setup/runtime_metrics.sql").read_text(encoding="utf-8"))
    metrics = dict(zip((c[0] for c in cursor.description), cursor.fetchone(), strict=True))
    assert metrics["queued_jobs"] == 2 and metrics["queued_workflow_jobs"] == 1
    assert "workflow_run_id" not in metrics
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


def test_no_new_delivery_or_extra_charge_during_a_manual_batch(db):
    graph = definition(db, {task(db): []})
    parent = {"goal_id": graph["goal_id"]}
    run = {"run_id": workflow(db, "start", graph)["run_id"]}
    lease = workflow(db, "claim", run)
    assert scan(db) == []
    assert scalar(db, "SELECT count(*) FROM dispatch_jobs") == 0
    waiting = workflow(db, "finish", finish(lease))
    assert waiting["steps"][0]["state"] == "waiting"
    # The parent is due, but the manual worker already observed the task.
    # Adopt the step schedule without spending a second check.
    (job,) = scan(db)
    assert dispatch(db, "work", job) == {"status": "completed"}
    # The workflow emits UTC while the parent uses the database session's time zone.
    db.cursor().execute("SET LOCAL TIME ZONE 'Asia/Kolkata'")
    current = call(db, "get", parent)
    scheduled = datetime.fromisoformat(waiting["steps"][0]["next_check_at"])
    assert scheduled.tzinfo is not None
    assert datetime.fromisoformat(current["next_check_at"]) == scheduled
    assert current["checks_used"] == 1 and current["state"] == "active"
    assert scan(db) == []
    db.cursor().execute("UPDATE tasks SET status='done'")
    db.commit()
    (fresh,) = scan(db)
    assert dispatch(db, "work", fresh) == {"status": "completed"}
    assert call(db, "get", parent)["state"] == "completed"


@pytest.mark.parametrize("attempts", [1, 5])
def test_reissue_and_retry_exhaustion_wait_for_manual_lease_and_backoff(db, attempts):
    graph = definition(db, {task(db): []})
    parent = {"goal_id": graph["goal_id"]}
    run = {"run_id": workflow(db, "start", graph)["run_id"]}
    (job,) = scan(db)
    lease = workflow(db, "claim", run)
    db.cursor().execute(
        "UPDATE dispatch_jobs SET attempts=%s, available_at=now()-interval '1 second'",
        (attempts,),
    )
    db.commit()
    assert scan(db) == []
    assert call(db, "get", parent)["state"] == "active"
    db.cursor().execute(
        "UPDATE workflow_steps SET lease_until=now()-interval '1 second', "
        "next_check_at=now()+interval '30 seconds'"
    )
    db.commit()
    assert scan(db) == []
    assert dispatch(db, "work", job) == {"status": "retry"}
    assert scalar(db, "SELECT attempts FROM dispatch_jobs WHERE state='queued'") == attempts
    assert call(db, "get", parent)["checks_used"] == 1
    expire(db, lease)
    if attempts == 5:
        assert scan(db) == []
        assert call(db, "get", parent)["state"] == "paused"
    else:
        assert scan(db) == [job]
        assert dispatch(db, "work", job) == {"status": "completed"}
        assert call(db, "get", parent)["checks_used"] == 2
    assert workflow(db, "finish", finish(lease)) == {"error": "conflict"}


def test_simultaneous_redelivery_has_one_terminal_receipt(db):
    lesson = task(db)
    goal = target(db, lesson)
    db.cursor().execute("UPDATE tasks SET status='done'")
    job, = scan(db)
    database = scalar(db, "SELECT current_database()")
    barrier = Barrier(2, timeout=20)

    def deliver():
        with closing(connect(database)) as worker:
            worker.cursor().execute("SET LOCAL statement_timeout='10s'")
            barrier.wait()
            return dispatch(worker, "work", job)["status"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = [pool.submit(deliver) for _ in range(2)]
        assert sorted(r.result() for r in responses) == ["completed", "duplicate"]
    final = call(db, "get", goal)
    assert final["state"] == "completed" and final["checks_used"] == 1
    assert [notice["kind"] for notice in final["notifications"]] == ["completed"]
    assert scan(db) == []


def test_cancelled_goal_cannot_wake_or_consume_an_inflight_delivery(db):
    lesson = task(db)
    goal = target(db, lesson)
    job, = scan(db)
    cancelled = call(db, "cancel", dict(goal, key=key(), version=1))
    assert cancelled["state"] == "cancelled" and cancelled["next_check_at"] is None
    assert dispatch(db, "work", job)["status"] == "stale"
    db.cursor().execute("UPDATE tasks SET status='done'")
    assert scan(db) == []
    assert dispatch(db, "work", job)["status"] == "duplicate"
    assert call(db, "get", goal)["checks_used"] == 0


def test_unbound_malformed_and_injected_dispatch_jobs_fail_closed(db):
    goal = target(db, task(db))
    (bound,) = scan(db)
    assert dispatch(db, "work", {"job_id": key()}) == {"status": "stale"}
    for bad in (
        {"job_id": "not-a-uuid"},
        dict(bound, tenant_id=TENANT),
        dict(bound, owner_id=OWNER),
        dict(bound, workflow_id=key()),
        dict(bound, workflow_run_id=key()),
    ):
        assert dispatch(db, "work", bad) == {"error": "invalid"}
    for bad_scan in ({"limit": 0}, {"limit": 21}, {"limit": 1, "tenant_id": TENANT}):
        assert dispatch(db, "scan", bad_scan) == {"error": "invalid"}
    assert call(db, "get", goal)["checks_used"] == 0
    assert scalar(db, "SELECT state FROM dispatch_jobs WHERE job_id=%s", (bound["job_id"],)) == (
        "queued"
    )


def test_flat_goal_missing_task_and_manual_race_without_worker(db):
    first, second = task(db), task(db)
    goal = target(db, first, second)
    (queued,) = scan(db)
    lease = call(db, "claim", {})
    assert lease["goal_id"] == goal["goal_id"]
    # Task removal while manual lease is active must not steal the lease or double-charge.
    db.cursor().execute("DELETE FROM tasks WHERE id=%s", (second,))
    db.commit()
    assert dispatch(db, "work", queued) == {"status": "stale"}
    assert scan(db) == []
    first_check = call(db, "checkpoint", lease)
    assert first_check["blocker"] == "missing_task" and first_check["checks_used"] == 1
    db.cursor().execute(
        "UPDATE task_goals SET next_check_at=now()-interval '1 second' WHERE goal_id=%s",
        (goal["goal_id"],),
    )
    db.commit()
    repeat_lease = call(db, "claim", {})
    repeat_check = call(db, "checkpoint", repeat_lease)
    assert repeat_check["blocker"] == "missing_task" and repeat_check["checks_used"] == 2
    notices = call(db, "get", goal)["notifications"]
    assert [n["kind"] for n in notices] == ["blocked"]


def test_parallel_review_skill_dispatches_and_completes_once(db):
    a, b, c = task(db), task(db), task(db)
    goal = target(db, a, b, c)
    db.cursor().execute("SET LOCAL ROLE pacetrellis_app")
    launch = scalar(
        db,
        "SELECT skill_command(%s,%s,'skill_launch',%s::jsonb)",
        (TENANT, OWNER, json.dumps({"goal_id": goal["goal_id"], "key": key(),
                                    "skill": "parallel-review/v1"})),
    )
    db.commit()
    run = {"run_id": launch["run_id"]}
    db.cursor().execute("UPDATE tasks SET status='done'")
    db.commit()
    (first,) = scan(db)
    assert dispatch(db, "work", first) == {"status": "completed"}
    assert dispatch(db, "work", first) == {"status": "duplicate"}
    mid = workflow(db, "get", run)
    assert mid["state"] == "active"
    assert [s["state"] for s in mid["steps"]] == ["completed", "completed", "pending"]
    (second,) = scan(db)
    assert dispatch(db, "work", second) == {"status": "completed"}
    done = call(db, "get", goal)
    assert done["state"] == "completed" and done["next_check_at"] is None
    assert [n["kind"] for n in done["notifications"]].count("completed") == 1
    assert scan(db) == []
