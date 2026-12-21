"""Read the owner console via the private command on disposable PostgreSQL."""

import json
import os
from datetime import datetime, timedelta

import pytest
from test_release_postgres import OWNER, TENANT, operational_database
from test_task_goal_postgres import call, key, plan, scalar, task
from test_workflow_postgres import definition, workflow

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_HOST"), reason="requires disposable PostgreSQL"
)


def overview(db, *, owner=OWNER, tenant=TENANT, op="console_overview", **payload):
    db.cursor().execute("SET LOCAL ROLE productivity_app")
    result = scalar(
        db, "SELECT console_command(%s,%s,%s,%s::jsonb)",
        (tenant, owner, op, json.dumps(payload)),
    )
    db.commit()
    return result


def test_console_role_isolation_revocation_and_no_input_overrides():
    with operational_database() as db:
        actor = key()
        db.cursor().execute(
            "SELECT * FROM provision_tenant_member(%s,%s,%s,'test','planner','member')",
            (TENANT, OWNER, actor),
        )
        own = call(db, "create", dict(plan(task(db, actor)), key=key()), owner=actor)
        assert overview(db)["goals"] == []
        result = overview(db, owner=actor)
        assert result["goals"][0]["goal_id"] == own["goal_id"]
        assert datetime.fromisoformat(result["updated_at"]).utcoffset() == timedelta(0)
        assert overview(db, owner_id=actor) == {"error": "invalid"}
        assert overview(db, op="console_update") == {"error": "invalid"}
        assert overview(db, tenant=key(), owner=actor) == {"error": "forbidden"}
        db.cursor().execute("SELECT * FROM revoke_tenant_member(%s,%s,%s)", (TENANT, OWNER, actor))
        db.commit()
        assert overview(db, owner=actor) == {"error": "forbidden"}


def test_console_checkpoint_order_workflow_reference_and_bounded_results():
    with operational_database() as db:
        a, b = task(db), task(db)
        payload = dict(plan(a, b), key=key(), deadline="2000-01-01T00:00:00Z")
        first = call(db, "create", payload)
        db.cursor().execute("UPDATE tasks SET status='done' WHERE id=%s", (a,))
        claim = call(db, "claim", {})
        snapshot = call(db, "checkpoint", claim)
        graph = workflow(db, "start", definition(db, {b: []}))
        for action in ("pause", "cancel"):
            extra = call(db, "create", dict(plan(b), key=key()))
            call(db, action, {"goal_id": extra["goal_id"], "key": key(), "version": 1})
        rows = overview(db)["goals"]
        assert rows[0] == {
            "goal_id": first["goal_id"], "outcome": first["outcome"], "state": "active",
            "version": snapshot["version"], "deadline": payload["deadline"].replace("Z", "+00:00"),
            "done_count": 1, "total": 2, "blocker": "overdue", "checks_left": 7, "run_id": None,
        }
        assert rows[1]["run_id"] == graph["run_id"]
        assert {r["state"] for r in rows[2:]} == {"paused", "cancelled"}
        db.cursor().execute(
            "INSERT INTO task_goals(tenant_id,owner_id,task_ids,source_request,outcome,"
            "deadline,max_checks,check_interval_seconds) SELECT %s,%s,ARRAY[%s]::bigint[],"
            "'private request','Finish','2100-01-01',8,60 FROM generate_series(1,101)",
            (TENANT, OWNER, b),
        )
        rows = overview(db)["goals"]
        assert len(rows) == 100 and rows[0]["goal_id"] == first["goal_id"]
        assert overview(db)["goals"] == rows
