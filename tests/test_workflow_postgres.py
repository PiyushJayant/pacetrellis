"""Exercise the workflow state machine through the real application role."""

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
    with operational_database() as conn:
        yield conn


def workflow(conn, action, payload, *, tenant=TENANT, owner=OWNER):
    conn.cursor().execute("SET LOCAL ROLE productivity_app")
    result = scalar(
        conn,
        "SELECT workflow_command(%s,%s,%s,%s::jsonb)",
        (tenant, owner, f"workflow_{action}", json.dumps(payload)),
    )
    conn.commit()
    return result


def definition(conn, dependencies, *, owner=OWNER, attempts=3):
    goal = call(conn, "create", dict(plan(*dependencies), key=key()), owner=owner)
    return {
        "goal_id": goal["goal_id"],
        "key": key(),
        "steps": [{"task_id": i, "depends_on": parents} for i, parents in dependencies.items()],
        "max_parallel": 2,
        "max_attempts": attempts,
    }


def finish(lease):
    # The worker supplies only the lease, never its own decision on task completion.
    return {"run_id": lease["run_id"], "lease_id": lease["lease_id"]}


def expire(conn, lease):
    conn.cursor().execute(
        "UPDATE workflow_steps SET lease_until=now()-interval '10 seconds', "
        "next_check_at=now()-interval '1 second' WHERE run_id=%s AND lease_id=%s",
        (lease["run_id"], lease["lease_id"]),
    )
    conn.commit()


@pytest.mark.parametrize("blocker", [None, "overdue", "missing_task"])
def test_manual_batch_refreshes_parent_once_before_the_join(db, blocker):
    first, second = task(db), task(db)
    request = definition(db, {first: [], second: [first]})
    parent = {"goal_id": request["goal_id"]}
    run = {"run_id": workflow(db, "start", request)["run_id"]}
    lease = workflow(db, "claim", run)
    assert lease["task_ids"] == [first]
    db.cursor().execute("UPDATE tasks SET status='done' WHERE id=%s", (first,))
    if blocker == "overdue":
        db.cursor().execute(
            "UPDATE task_goals SET deadline=now()-interval '1 minute' WHERE goal_id=%s",
            (request["goal_id"],),
        )
    elif blocker == "missing_task":
        db.cursor().execute("DELETE FROM tasks WHERE id=%s", (second,))
    db.commit()

    # No dispatch or extra parent check runs between the manual batch and the read.
    response = workflow(db, "finish", finish(lease))
    assert response["state"] == "active"
    goal = call(db, "get", parent)
    assert goal["state"] == "active" and goal["checks_used"] == 1
    assert goal["done_ids"] == [first] and goal["done_count"] == 1
    assert goal["blocker"] == blocker
    notice, = goal["notifications"]
    assert notice["kind"] == ("blocked" if blocker else "progress")
    assert notice["done_count"] == 1 and notice["version"] == goal["version"]

    # A lost response must not advance the goal or send a second notification.
    assert workflow(db, "finish", finish(lease)) == response
    assert call(db, "get", parent) == goal


def test_cycle_rejection_parallel_claims_and_fan_in(db):
    database = scalar(db, "SELECT current_database()")
    a, b, c, join = [task(db) for _ in range(4)]
    request = definition(db, {a: [], b: [], c: [], join: [a, b, c]})
    cycle = dict(
        request,
        key=key(),
        steps=[dict(request["steps"][0], depends_on=[join]), *request["steps"][1:]],
    )
    assert workflow(db, "start", cycle) == {"error": "invalid"}
    started = workflow(db, "start", request)
    run = {"run_id": started["run_id"]}
    assert workflow(db, "start", request) == started
    assert workflow(db, "start", dict(request, max_parallel=1)) == {"error": "conflict"}

    # Even when all facts are already true, a join cannot bypass its predecessors.
    db.cursor().execute("UPDATE tasks SET status='done' WHERE tenant_id=%s", (TENANT,))
    db.commit()
    ready = Barrier(2, timeout=15)

    def claim():
        with closing(connect(database)) as worker:
            worker.cursor().execute("SET LOCAL statement_timeout='5s'")
            ready.wait()
            return workflow(worker, "claim", run)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(claim) for _ in range(2)]
        results = [f.result(timeout=30) for f in futures]
    assert results.count({"idle": True}) == 1
    first = next(r for r in results if "lease_id" in r)
    assert len(first["task_ids"]) == 2
    assert set(first["task_ids"]) < {a, b, c}
    snapshot = workflow(db, "finish", finish(first))
    assert sum(s["state"] == "completed" for s in snapshot["steps"]) == 2
    assert workflow(db, "finish", finish(first)) == snapshot
    last_root = workflow(db, "claim", run)
    assert set(last_root["task_ids"]) == {a, b, c} - set(first["task_ids"])
    workflow(db, "finish", finish(last_root))
    final_batch = workflow(db, "claim", run)
    assert final_batch["task_ids"] == [join]
    result = workflow(db, "finish", finish(final_batch))
    assert result["state"] == "completed"
    assert all(s["state"] == "completed" for s in result["steps"])
    assert workflow(db, "finish", finish(final_batch)) == result
    goal = call(db, "get", {"goal_id": request["goal_id"]})
    assert goal["state"] == "completed" and goal["next_check_at"] is None
    assert [n["kind"] for n in goal["notifications"]].count("completed") == 1


def test_expired_worker_cannot_commit_after_reclaim_pause_or_cancel(db):
    request = definition(db, {task(db): []})
    run = {"run_id": workflow(db, "start", request)["run_id"]}
    parent = {"goal_id": request["goal_id"]}
    stale = workflow(db, "claim", run)
    expire(db, stale)
    assert workflow(db, "finish", finish(stale)) == {"error": "conflict"}
    current = workflow(db, "claim", run)
    assert current["lease_id"] != stale["lease_id"]
    assert workflow(db, "finish", finish(stale)) == {"error": "conflict"}
    goal = call(db, "get", parent)
    paused = call(db, "pause", dict(parent, key=key(), version=goal["version"]))
    assert paused["state"] == "paused"
    assert workflow(db, "finish", finish(current)) == {"error": "conflict"}
    assert workflow(db, "get", run)["state"] == "paused"
    active = call(db, "resume", dict(parent, key=key(), version=paused["version"]))
    assert active["state"] == "active"
    new = workflow(db, "claim", run)
    assert new["lease_id"] != current["lease_id"]
    cancelled = call(db, "cancel", dict(parent, key=key(), version=active["version"]))
    assert cancelled["state"] == "cancelled"
    assert workflow(db, "finish", finish(new)) == {"error": "conflict"}
    assert workflow(db, "get", run)["state"] == "cancelled"


def test_exhausted_attempts_need_explicit_versioned_retry(db):
    request = definition(db, {task(db): []}, attempts=1)
    run = {"run_id": workflow(db, "start", request)["run_id"]}
    stale = workflow(db, "claim", run)
    expire(db, stale)
    assert workflow(db, "claim", run) == {"idle": True}
    failed = workflow(db, "get", run)
    assert failed["state"] == "failed" and failed["steps"][0]["state"] == "failed"
    retry = dict(run, version=failed["version"], key=key())
    assert workflow(db, "retry", dict(retry, version=failed["version"] + 1)) == {
        "error": "conflict"
    }
    restarted = workflow(db, "retry", retry)
    assert restarted["state"] == "active"
    assert workflow(db, "retry", retry) == restarted
    fresh = workflow(db, "claim", run)
    assert fresh["lease_id"] != stale["lease_id"]
    waiting = workflow(db, "finish", finish(fresh))
    assert waiting["state"] == "active" and waiting["steps"][0]["state"] == "waiting"
    assert workflow(db, "claim", run) == {"idle": True}


def test_foreign_run_and_revoked_worker_are_denied(db):
    member, other = key(), key()
    cursor = db.cursor()
    cursor.execute(
        "SELECT * FROM provision_tenant_member(%s,%s,%s,'test','learner','member')",
        (TENANT, OWNER, member),
    )
    cursor.execute("INSERT INTO tenants(id,name) VALUES (%s,'other')", (other,))
    cursor.execute(
        "INSERT INTO tenant_memberships(tenant_id,subject_id,role) VALUES (%s,%s,'owner')",
        (other, member),
    )
    request = definition(db, {task(db, member): []}, owner=member)
    run = {"run_id": workflow(db, "start", request, owner=member)["run_id"]}
    for action in ("get", "claim"):
        assert workflow(db, action, run) == {"error": "not_found"}
        assert workflow(db, action, run, tenant=other, owner=member) == {"error": "not_found"}
    lease = workflow(db, "claim", run, owner=member)
    cursor.execute("SELECT * FROM revoke_tenant_member(%s,%s,%s)", (TENANT, OWNER, member))
    db.commit()
    for op, payload in (("finish", finish(lease)), ("get", run), ("start", request)):
        assert workflow(db, op, payload, owner=member) == {"error": "forbidden"}
