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


def test_migration_0040_audit_fixes_and_0039_edge_cases():
    with operational_database() as db:
        cursor = db.cursor()
        # 1. workflow_start, workflow_retry, skill_launch include enriched step titles,
        #    and workflow_retry increments workflow_runs.version exactly once.
        long_title = "T" * 200
        t1 = task(db, title=long_title)
        t2 = task(db, title="Second step")
        req = definition(db, {t1: [], t2: [t1]}, attempts=1)
        started = workflow(db, "start", req)
        assert [s["title"] for s in started["steps"]] == ["T" * 180, "Second step"]
        cursor.execute(
            "UPDATE workflow_runs SET state='failed', failure_reason='worker_timeout', "
            "version=version+1 WHERE run_id=%s RETURNING version",
            (started["run_id"],),
        )
        failed_version = cursor.fetchone()[0]
        cursor.execute(
            "UPDATE task_goals SET state='paused', next_check_at=NULL, version=version+1 "
            "WHERE goal_id=%s",
            (req["goal_id"],),
        )
        db.commit()
        retried = workflow(
            db, "retry", {"run_id": started["run_id"], "version": failed_version, "key": key()}
        )
        assert retried["state"] == "active"
        assert retried["version"] == failed_version + 1
        assert [s["title"] for s in retried["steps"]] == ["T" * 180, "Second step"]

        # Deleted task omits title key on workflow_get
        cursor.execute("DELETE FROM tasks WHERE id=%s", (t2,))
        db.commit()
        fetched = workflow(db, "get", {"run_id": started["run_id"]})
        assert fetched["steps"][0]["title"] == "T" * 180
        assert "title" not in fetched["steps"][1]

        # skill_launch returns enriched step titles
        st1 = task(db, title="Alpha")
        st2 = task(db, title="Beta")
        skill_goal = call(db, "create", dict(plan(st1, st2), key=key()))["goal_id"]
        cursor.execute("SET LOCAL ROLE pacetrellis_app")
        skill_payload = {
            "goal_id": skill_goal, "skill": "learning-sequence/v1", "key": key(),
        }
        launched = scalar(
            db,
            "SELECT public.skill_command(%s,%s,'skill_launch',%s::jsonb)",
            (TENANT, OWNER, json.dumps(skill_payload)),
        )
        db.commit()
        assert [s["title"] for s in launched["steps"]] == ["Alpha", "Beta"]

        # 2. Invalid JSON/UUID payloads return invalid / SQLSTATE 22023 instead of 22P02.
        cursor.execute("SET LOCAL ROLE pacetrellis_app")
        bad_skill = {"goal_id": "not-a-uuid", "skill": "learning-sequence/v1", "key": key()}
        assert scalar(
            db, "SELECT public.skill_command(%s,%s,'skill_launch',%s::jsonb)",
            (TENANT, OWNER, json.dumps(bad_skill)),
        ) == {"error": "invalid"}
        assert scalar(
            db, "SELECT public.skill_command(%s,%s,'skill_launch','[]'::jsonb)", (TENANT, OWNER)
        ) == {"error": "invalid"}
        db.commit()

        for bad_payload in (
            "[]",
            json.dumps({"tenant_id": "bad-uuid", "actor": OWNER}),
            json.dumps({"tenant_id": TENANT, "actor": OWNER, "extra": 1}),
        ):
            cursor.execute("SET LOCAL ROLE pacetrellis_app")
            with pytest.raises(Exception) as exc:
                cursor.execute("SELECT public.invitation_command('list',%s::jsonb)", (bad_payload,))
            assert exc.value.args[0]["C"] == "22023"
            db.rollback()

        # Expired invitation excluded from list
        expired_inv = scalar(
            db,
            "SELECT public.invitation_command('issue',%s::jsonb)",
            (json.dumps({"tenant_id": TENANT, "actor": OWNER, "target": key(), "role": "member"}),),
        )["invitation_id"]
        cursor.execute(
            "UPDATE membership_invitations SET created_at=now()-interval '2 days', "
            "expires_at=now()-interval '1 day' WHERE invitation_id=%s",
            (expired_inv,),
        )
        db.commit()
        cursor.execute("SET LOCAL ROLE pacetrellis_app")
        listed_invs = scalar(
            db,
            "SELECT public.invitation_command('list',%s::jsonb)",
            (json.dumps({"tenant_id": TENANT, "actor": OWNER}),),
        )["invitations"]
        db.commit()
        assert all(item["invitation_id"] != expired_inv for item in listed_invs)

        # 3. console_goal_tasks / console_note_get invalid inputs & truncation
        assert overview(db, op="console_goal_tasks", goal_id="bad") == {"error": "invalid"}
        assert overview(db, op="console_note_get", note_id=0) == {"error": "invalid"}
        assert overview(db, op="console_note_get", note_id="7") == {"error": "invalid"}
        assert overview(db, op="console_note_get", note_id=1, extra=True) == {"error": "invalid"}

        # 4. action_list delete_event target & deleted-target fallback
        cursor.execute(
            "INSERT INTO events(tenant_id,created_by_subject_id,title,date,time,starts_at,"
            "event_timezone,duration_minutes,description) VALUES(%s,%s,%s,CURRENT_DATE+1,"
            "TIME '10:00',((CURRENT_DATE+1)+TIME '10:00') AT TIME ZONE 'UTC','UTC',30,'d') "
            "RETURNING id",
            (TENANT, OWNER, "E" * 200),
        )
        event_id = cursor.fetchone()[0]
        db.commit()
        cursor.execute("SET LOCAL ROLE pacetrellis_app")
        scalar(
            db, "SELECT public.action_command(%s,%s,'action_propose',%s::jsonb)",
            (TENANT, OWNER, json.dumps({"operation": "delete_event", "ids": [event_id]})),
        )
        event_list = scalar(
            db, "SELECT public.action_command(%s,%s,'action_list','{}'::jsonb)", (TENANT, OWNER)
        )["approvals"]
        db.commit()
        assert event_list[0]["targets"] == [{"id": event_id, "title": "E" * 180, "kind": "event"}]
        cursor.execute("DELETE FROM events WHERE id=%s", (event_id,))
        db.commit()
        cursor.execute("SET LOCAL ROLE pacetrellis_app")
        deleted_list = scalar(
            db, "SELECT public.action_command(%s,%s,'action_list','{}'::jsonb)", (TENANT, OWNER)
        )["approvals"]
        db.commit()
        assert deleted_list[0]["targets"] == [{"id": event_id, "title": None, "kind": None}]

        # 5. NULL-bypass rejected in apply_activity_export_tokens & 1-arg export overload revoked.
        for bad_batch in (
            [{"event_id": 1, "tenant_token": None, "subject_token": "a" * 64}],
            [{"event_id": 1, "tenant_token": "a" * 64}],
            "not-an-array",
        ):
            with pytest.raises(Exception) as exc:
                cursor.execute(
                    "SELECT public.apply_activity_export_tokens(%s::jsonb)",
                    (json.dumps(bad_batch),),
                )
            assert exc.value.args[0]["C"] == "22023"
            db.rollback()
        assert not scalar(
            db,
            "SELECT has_function_privilege('pacetrellis_privacy',"
            "'public.list_pending_analytics_export(integer)','execute')",
        )
        assert not scalar(
            db,
            "SELECT has_function_privilege('pacetrellis_privacy',"
            "'public.apply_activity_subject_tokens(jsonb)','execute')",
        )
        assert not scalar(
            db,
            "SELECT has_function_privilege('pacetrellis_app',"
            "'public.workflow_enriched_snapshot(uuid,uuid,workflow_runs)','execute')",
        )

        # 6. Index hygiene checks
        assert scalar(
            db, "SELECT to_regclass('public.dispatch_jobs_finished_at_idx') IS NOT NULL"
        )
        assert scalar(
            db, "SELECT to_regclass('public.task_goals_terminal_updated_at_idx') IS NOT NULL"
        )
        assert scalar(
            db, "SELECT to_regclass('public.membership_invitations_tenant_expiry_idx') IS NOT NULL"
        )
        assert scalar(
            db, "SELECT to_regclass('public.activity_events_tenant_occurred_at_idx') IS NULL"
        )

