"""Rehearse populated upgrades from each earlier release while app and queue state survive."""

import json
from contextlib import closing
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest
from migration_fixtures import UPGRADE_BASELINES
from test_action_approvals_postgres import decide, invoke
from test_console_postgres import overview
from test_dispatch_postgres import dispatch, scan
from test_learning_postgres import inputs
from test_release_postgres import OWNER, TENANT, connect, operational_database, render
from test_task_goals_postgres import scalar
from test_workflows_postgres import definition, workflow

from setup.migration_runner import (
    apply_migrations,
    discover_migrations,
    migration_manifest_sha256,
    plan_migrations,
)

pytestmark = pytest.mark.postgres

# A suffix automatically adds the previous serving release to both rehearsals.
MIGRATIONS = discover_migrations(Path("setup"))
BASELINES = tuple(pair for pair in UPGRADE_BASELINES if pair[0] < len(MIGRATIONS))


def session(db, operation, **values):
    db.cursor().execute("SET LOCAL ROLE pacetrellis_app")
    result = scalar(
        db, "SELECT runtime_command(%s,%s,%s,%s::jsonb)",
        (TENANT, OWNER, operation, json.dumps({"session_id": "upgrade", **values})),
    )
    db.commit()
    assert "error" not in result and "conflict" not in result
    return result


def upgrade(database, count, manifest):
    migrations = [replace(item, sql=render(item.sql)) for item in MIGRATIONS]
    baseline = migrations[:count]
    assert migration_manifest_sha256(baseline) == manifest
    pending = [item.version for item in migrations[count:]]
    assert pending
    with closing(connect(database)) as deployer:
        deployer.autocommit = True
        cursor = deployer.cursor()
        cursor.execute("SET lock_timeout='5s'")
        plan = plan_migrations(cursor, migrations)
        assert plan.manifest_sha256 == migration_manifest_sha256(MIGRATIONS)
        assert plan.applied == tuple(item.version for item in baseline)
        assert plan.pending == tuple(pending)
        assert apply_migrations(cursor, migrations) == pending
        complete = plan_migrations(cursor, migrations)
        assert complete.applied == plan.known and not complete.pending
        assert apply_migrations(cursor, migrations) == []
        assert plan_migrations(cursor, migrations) == complete
        cursor.close()


def public_grants(db):
    # Compare names and grants, never OIDs, across independently created databases.
    cursor = db.cursor()
    cursor.execute("""
        SELECT 'relation', relname::text, relacl::text FROM pg_class
         WHERE relnamespace='public'::regnamespace AND relkind IN ('r','v','m','S','p')
        UNION ALL
        SELECT 'column', c.relname || '.' || a.attname, a.attacl::text
          FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
         WHERE c.relnamespace='public'::regnamespace AND a.attacl IS NOT NULL
        UNION ALL
        SELECT 'function', oid::regprocedure::text, proacl::text FROM pg_proc
         WHERE pronamespace='public'::regnamespace
         ORDER BY 1,2
    """)
    return cursor.fetchall()


def test_fresh_and_upgraded_schemas_have_matching_grants():
    # These fixtures own fixed cluster roles. Close each before starting the next.
    with operational_database() as db:
        expected = public_grants(db)
        cursor = db.cursor()
        cursor.execute("""
            SELECT rolname, proname FROM pg_roles CROSS JOIN pg_proc
             WHERE rolname IN ('pacetrellis_app','pacetrellis_analytics','pacetrellis_dispatch',
                                'pacetrellis_privacy','pacetrellis_cdc')
               AND pronamespace='public'::regnamespace
               AND proname IN ('runtime_command','runtime_history_command',
                               'runtime_storage_command','track_event_review_version',
                               'reporting_actor_active')
               AND has_function_privilege(rolname, pg_proc.oid, 'EXECUTE')
        """)
        assert {tuple(row) for row in cursor.fetchall()} == {
            ("pacetrellis_app", "runtime_command"),
            ("pacetrellis_analytics", "reporting_actor_active"),
        }
    for count, manifest in BASELINES:
        with operational_database(through=count) as db:
            upgrade(scalar(db, "SELECT current_database()"), count, manifest)
            assert public_grants(db) == expected


@pytest.mark.parametrize("count,manifest", BASELINES)
def test_upgrade_from_merged_release_preserves_data_and_pending_actions(count, manifest):
    with operational_database(through=count) as db:
        database = scalar(db, "SELECT current_database()")
        db.cursor().execute(render(Path("setup/seed_demo.sql").read_text(encoding="utf-8")))
        task_id = scalar(db, "SELECT id FROM tasks")
        note = scalar(db, "SELECT to_jsonb(n) FROM notes n")
        event = scalar(db, "SELECT to_jsonb(e) FROM events e")
        graph = definition(db, {task_id: []})
        run = workflow(db, "start", graph)
        job, = scan(db)
        proposal = invoke(db, "propose", {
            "operation": "update_task_status", "ids": [task_id], "status": "done",
        })
        serving_inbox = invoke(db, "list", {})
        created = session(db, "session_create", state={"user:preference": "morning"})
        session(db, "session_append", version=created["version"], state={"lesson": 1},
                event={"id": "turn-1", "timestamp": 1, "author": "user"})
        history = session(db, "session_get")
        goals = overview(db)["goals"]
        busy = inputs(db, graph)["busy"]
        assert len(busy) == 1 and len(history["events"]) == 1

        # Migrate from a separate connection. Older clients must still work
        # through their original connection, including pre-upgrade receipts.
        upgrade(database, count, manifest)
        assert scalar(db, "SELECT to_jsonb(n) FROM notes n") == note
        assert scalar(db, "SELECT to_jsonb(e) FROM events e") == {
            **event, "starts_at": None, "event_timezone": None, "review_version": 1,
        }
        assert scalar(db, "SELECT count(*) FROM create_receipts") == 0
        assert session(db, "session_get") == history
        assert session(db, "session_page", num_recent_events=1) == {
            **history, "before_version": None,
        }
        assert overview(db)["goals"] == goals
        assert overview(db, op="console_tasks")["tasks"][0]["task_id"] == task_id
        assert inputs(db, graph)["busy"] == busy
        assert workflow(db, "start", graph) == run
        # 0033 pins action serialization to UTC. The instant must survive unchanged.
        inbox = invoke(db, "list", {})
        returned, = inbox["approvals"]
        assert datetime.fromisoformat(returned["expires_at"]) == datetime.fromisoformat(
            proposal["expires_at"]
        )
        # Strict serving clients reject extra keys. Only the new client requests titles.
        assert returned == dict(proposal, expires_at=returned["expires_at"])
        enriched = invoke(db, "list", {"include_targets": True})
        target = {
            "id": task_id,
            "kind": "task",
            "title": scalar(db, "SELECT title FROM tasks WHERE id=%s", (task_id,)),
        }
        assert enriched == {"approvals": [dict(returned, targets=[target])]}
        if count in (39, 40):
            assert serving_inbox == enriched
        else:
            assert serving_inbox == {"approvals": [proposal]}
        decision = decide(proposal)
        assert invoke(db, "approve", decision)["state"] == "approved"
        assert invoke(db, "approve", decision)["state"] == "approved"
        assert dispatch(db, "work", job)["status"] == "completed"
        assert dispatch(db, "work", job)["status"] == "duplicate"
        assert overview(db)["goals"][0]["state"] == "completed"

        # Both signatures must remain callable during the maintenance job rollout.
        db.cursor().execute("SET LOCAL ROLE pacetrellis_privacy")
        assert scalar(db, "SELECT rollup_and_purge_activity(90)") == 0
        assert scalar(db, "SELECT rollup_and_purge_activity(90, 1)") == 0
