"""Read the owner console via the private command on disposable PostgreSQL."""

import json
from datetime import datetime, timedelta

import pytest
from test_release_postgres import OWNER, TENANT, add_member_and_tenant, operational_database
from test_task_goals_postgres import call, key, plan, scalar, task
from test_workflows_postgres import definition, workflow

pytestmark = pytest.mark.postgres


def overview(db, *, owner=OWNER, tenant=TENANT, op="console_overview", **payload):
    db.cursor().execute("SET LOCAL ROLE pacetrellis_app")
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


def test_task_picker_paginates_owned_open_tasks_and_rechecks_membership():
    with operational_database() as db:
        op = "console_tasks"
        peer, other = key(), key()
        empty = {"tasks": [], "next_before_id": None}
        assert overview(db, op=op) == empty
        cursor = db.cursor()
        add_member_and_tenant(
            cursor, member=peer, external_subject="peer", other_tenant=other,
            other_owner=OWNER,
        )
        ids = [task(db, title="x" * 220) for _ in range(22)]
        cursor.execute("UPDATE tasks SET status='in_progress' WHERE id=%s", (ids[-1],))
        cursor.execute("UPDATE tasks SET status='done' WHERE id=%s", (task(db),))
        cursor.execute(
            "INSERT INTO tasks(tenant_id,created_by_subject_id,title) VALUES(%s,%s,'elsewhere')",
            (other, OWNER),
        )
        peer_id = task(db, peer, "Private")
        first = overview(db, op=op)
        assert [row["task_id"] for row in first["tasks"]] == ids[::-1][:20]
        assert first["tasks"][0] == {
            "task_id": ids[-1], "title": "x" * 180, "status": "in_progress",
        }
        assert first["next_before_id"] == ids[2]
        task(db, title="New since we opened the picker")
        second = overview(db, op=op, before_id=first["next_before_id"])
        assert [row["task_id"] for row in second["tasks"]] == ids[1::-1]
        assert second["next_before_id"] is None
        assert overview(db, op=op, before_id=ids[0]) == empty
        assert overview(db, op=op, owner=peer)["tasks"] == [
            {"task_id": peer_id, "title": "Private", "status": "pending"}
        ]
        for invalid in (0, -1, "4", 1.5, True, None, 2**53):
            assert overview(db, op=op, before_id=invalid) == {"error": "invalid"}
        assert overview(db, op=op, tenant_id=other) == {"error": "invalid"}
        assert overview(db, op=op, owner_id=peer) == {"error": "invalid"}
        assert overview(db, op=op, limit=2000) == {"error": "invalid"}
        assert not scalar(
            db, "SELECT has_function_privilege('pacetrellis_app',"
            "'public.console_goal_overview(uuid,uuid,text,jsonb)','execute')"
        )
        cursor.execute("SELECT * FROM revoke_tenant_member(%s,%s,%s)", (TENANT, OWNER, peer))
        assert overview(db, op=op, owner=peer, before_id=peer_id) == {"error": "forbidden"}


def test_migration_0039_console_enrichment_and_invitation_listing():
    with operational_database() as db:
        cursor = db.cursor()
        tid = task(db, title="Raft chapter 5")
        tid2 = task(db, title="Raft lab")
        created = call(db, "create", dict(plan(tid, tid2), key=key()))
        gid = created["goal_id"]
        peer = key()
        cursor.execute(
            "SELECT * FROM provision_tenant_member(%s,%s,%s,'test','admin2','admin')",
            (TENANT, OWNER, peer),
        )
        peer_task = task(db, peer, "Peer secret")
        peer_goal = call(db, "create", dict(plan(peer_task), key=key()), owner=peer)["goal_id"]

        cursor.execute(
            "INSERT INTO notes(tenant_id,created_by_subject_id,title,content,tags) "
            "VALUES(%s,%s,'Study notes','Body text','systems') RETURNING id",
            (TENANT, OWNER),
        )
        note_id = cursor.fetchone()[0]
        cursor.execute(
            "INSERT INTO notes(tenant_id,created_by_subject_id,title,content,tags) "
            "VALUES(%s,%s,'Peer note','Secret body','') RETURNING id",
            (TENANT, peer),
        )
        peer_note_id = cursor.fetchone()[0]
        cursor.execute("UPDATE tasks SET status='done' WHERE id=%s", (tid,))
        cursor.execute("DELETE FROM tasks WHERE id=%s", (tid2,))
        db.commit()

        gt = overview(db, op="console_goal_tasks", goal_id=gid)
        assert gt == {
            "goal_id": gid,
            "tasks": [
                {"task_id": tid, "title": "Raft chapter 5", "status": "done"},
                {"task_id": tid2, "title": None, "status": "missing"},
            ],
        }
        assert overview(db, op="console_goal_tasks", goal_id=peer_goal) == {"error": "not_found"}

        note = overview(db, op="console_note_get", note_id=note_id)
        assert note["note_id"] == note_id and note["title"] == "Study notes"
        assert note["content"] == "Body text" and note["tags"] == "systems"
        assert overview(db, op="console_note_get", note_id=peer_note_id) == {"error": "not_found"}

        # Approval target summary enrichment
        cursor.execute("SET LOCAL ROLE pacetrellis_app")
        scalar(
            db,
            "SELECT public.action_command(%s,%s,'action_propose',%s::jsonb)",
            (TENANT, OWNER, json.dumps({"operation": "delete_note", "ids": [note_id]})),
        )
        listed = scalar(
            db,
            "SELECT public.action_command(%s,%s,'action_list','{}'::jsonb)",
            (TENANT, OWNER),
        )
        db.commit()
        assert listed["approvals"][0]["targets"] == [
            {"id": note_id, "title": "Study notes", "kind": "note"}
        ]

        # Workflow step title enrichment
        wf_task = task(db, title="Consensus lab")
        graph = workflow(db, "start", definition(db, {wf_task: []}))
        cursor.execute("SET LOCAL ROLE pacetrellis_app")
        fetched = scalar(
            db,
            "SELECT public.workflow_command(%s,%s,'workflow_get',%s::jsonb)",
            (TENANT, OWNER, json.dumps({"run_id": graph["run_id"]})),
        )
        db.commit()
        assert fetched["steps"][0]["title"] == "Consensus lab"

        # Invitation listing: owner sees all active invitations; admin sees only own issued
        owner_inv = scalar(
            db,
            "SELECT public.invitation_command('issue',%s::jsonb)",
            (json.dumps({"tenant_id": TENANT, "actor": OWNER, "target": key(), "role": "member"}),),
        )["invitation_id"]
        admin_inv = scalar(
            db,
            "SELECT public.invitation_command('issue',%s::jsonb)",
            (json.dumps({"tenant_id": TENANT, "actor": peer, "target": key(), "role": "viewer"}),),
        )["invitation_id"]
        db.commit()

        cursor.execute("SET LOCAL ROLE pacetrellis_app")
        owner_list = scalar(
            db,
            "SELECT public.invitation_command('list',%s::jsonb)",
            (json.dumps({"tenant_id": TENANT, "actor": OWNER}),),
        )["invitations"]
        admin_list = scalar(
            db,
            "SELECT public.invitation_command('list',%s::jsonb)",
            (json.dumps({"tenant_id": TENANT, "actor": peer}),),
        )["invitations"]
        db.commit()
        assert {item["invitation_id"] for item in owner_list} == {owner_inv, admin_inv}
        assert [item["invitation_id"] for item in admin_list] == [admin_inv]

        for fn in (
            "public.console_command(uuid,uuid,text,jsonb)",
            "public.invitation_command(text,jsonb)",
            "public.action_command(uuid,uuid,text,jsonb)",
            "public.workflow_command(uuid,uuid,text,jsonb)",
        ):
            assert scalar(db, f"SELECT has_function_privilege('pacetrellis_app','{fn}','execute')")
            assert not scalar(db, f"SELECT has_function_privilege('public','{fn}','execute')")
