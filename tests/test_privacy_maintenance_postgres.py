"""Test bounded state cleanup through the maintenance role."""

import os
from contextlib import closing

import pytest
from test_action_approvals_postgres import decide, invoke
from test_booking_postgres import approval, booking, slot
from test_create_receipts_postgres import NOTE, TASK, command, payload
from test_membership_postgres import MEMBER, REQUEST, REVOKE, app_cursor, rejected
from test_release_postgres import OWNER, TENANT, connect, operational_database
from test_task_goal_postgres import scalar
from test_watch_postgres import RULE, complete
from test_watch_postgres import invoke as watch

from setup.privacy_job import run_erasure, run_retention

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_HOST"), reason="requires disposable PostgreSQL"
)
PURGE = "SELECT purge_expired_state(%s)"


def sweep(db, size):
    db.cursor().execute("SET LOCAL ROLE productivity_privacy")
    result = scalar(db, PURGE, (size,))
    assert all(0 <= n <= size for n in result.values())
    db.cursor().execute("RESET ROLE")
    return result


def test_same_key_receipts_survive_through_full_retry_window():
    with operational_database() as db:
        batch = payload([
            {"operation": "create_note", "args": NOTE},
            {"operation": "create_task", "args": TASK},
        ])
        single = payload(TASK)
        first = command(db, single)
        saved = command(db, batch, "create_batch")
        proposed = invoke(db, "propose", {
            "operation": "update_task_status", "ids": [first["id"]], "status": "done",
        })
        decision = decide(proposed)
        action = invoke(db, "approve", decision)
        start = scalar(db, "SELECT now()+interval '1 day'")
        proposal = booking(db, "propose", slot(start))
        consent = approval(proposal)
        approved = booking(db, "approve", consent)
        cursor = db.cursor()
        cursor.execute("SET LOCAL TIME ZONE 'America/New_York'")
        cursor.execute("UPDATE create_receipts SET created_at=now()-interval '720 hours'")
        cursor.execute("UPDATE calendar_bookings SET expires_at=now()-interval '720 hours'")
        cursor.execute("UPDATE action_approvals SET expires_at=now()-interval '720 hours'")
        expires = scalar(db, "SELECT now()-interval '720 hours'").isoformat()
        assert sum(sweep(db, 10).values()) == 0
        assert command(db, single) == dict(first, replayed=True)
        assert command(db, batch, "create_batch") == dict(saved, replayed=True)
        replay = booking(db, "approve", consent)
        assert replay["event_id"] == approved["event_id"] and replay["state"] == "approved"
        assert scalar(db, "SELECT expires_at=%s FROM calendar_bookings", (expires,))
        assert invoke(db, "approve", decision)["approval_id"] == action["approval_id"]
        assert scalar(db, "SELECT count(*) FROM events") == 1
        assert sweep(db, 1)["create_receipts"] == 1
        assert scalar(db, "SELECT count(*) FROM calendar_bookings") == 0
        assert scalar(db, "SELECT count(*) FROM action_approvals") == 0
        assert sweep(db, 1)["create_receipts"] == 1
        assert sum(sweep(db, 1).values()) == 0
        assert scalar(db, "SELECT count(*) FROM tasks") == 2
        assert scalar(db, "SELECT count(*) FROM notes") == 1
        assert scalar(db, "SELECT count(*) FROM events") == 1


def test_bounded_session_deletion_and_unrelated_state_survives(monkeypatch):
    for name, value in (
        ("PRIVACY_BATCH_SIZE", "2"), ("PRIVACY_MAX_BATCHES", "1"),
        ("PRIVACY_RETENTION_DAYS", "90"), ("PSEUDONYMIZATION_KEY", "a"*32),
    ):
        monkeypatch.setenv(name, value)
    with operational_database() as db:
        cursor = db.cursor()
        cursor.execute(
            "INSERT INTO chat_sessions(tenant_id,owner_id,session_id,updated_at) "
            "VALUES(%s,%s,'old',now()-interval '31 days'),(%s,%s,'active',now())",
            (TENANT, OWNER, TENANT, OWNER),
        )
        cursor.execute(
            "INSERT INTO chat_events SELECT tenant_id,owner_id,session_id,i,"
            "jsonb_build_object('id',i) FROM chat_sessions CROSS JOIN generate_series(1,5) i"
        )
        cursor.execute(
            "INSERT INTO chat_artifacts(tenant_id,owner_id,scope,filename,version,part,metadata,"
            "created_at) VALUES(%s,%s,'old','x',1,'{}','{}',now()-interval '31 days')",
            (TENANT, OWNER),
        )
        cursor.execute(
            "INSERT INTO chat_state(tenant_id,owner_id,state,updated_at) "
            "VALUES(%s,%s,'{}',now()-interval '31 days')", (TENANT, OWNER),
        )
        cursor.execute(
            "INSERT INTO scoped_memories(tenant_id,owner_id,topic,value,kind,source,expires_at) "
            "VALUES(%s,%s,'timezone','UTC','fact','user_confirmed',now()-interval '1 hour')",
            (TENANT, OWNER),
        )
        cursor.execute("SET ROLE productivity_privacy")
        db.commit()
        first = run_retention(db)
        assert first["expired_state"] == 5 and first["state_limit_reached"] == 1
        assert run_retention(db)["expired_state"] == 2
        assert run_retention(db)["expired_state"] == 2
        assert run_retention(db)["expired_state"] == 0
        cursor.execute("RESET ROLE")
        assert scalar(db, "SELECT session_id FROM chat_sessions") == "active"
        assert scalar(db, "SELECT count(*) FROM chat_events") == 5
        for table in ("chat_artifacts", "chat_state", "scoped_memories"):
            assert scalar(db, f"SELECT count(*) FROM {table}") == 0


def test_idle_quota_and_expired_invitations_resume_after_lock_and_rollback():
    with operational_database() as db:
        cursor = db.cursor()
        cursor.execute("SET TIME ZONE 'UTC'")
        cursor.execute("INSERT INTO tenant_quotas(tenant_id) VALUES(%s)", (TENANT,))
        cursor.execute(
            "INSERT INTO quota_days(tenant_id,day_utc) "
            "SELECT %s,current_date-i FROM generate_series(7,9) i", (TENANT,),
        )
        cursor.execute(
            "INSERT INTO quota_receipts(tenant_id,owner_id,request_key,day_utc,kind,reserved,"
            "settled) SELECT tenant_id,%s,gen_random_uuid(),day_utc,'tool',0,true FROM quota_days",
            (OWNER,),
        )
        cursor.execute(
            "INSERT INTO membership_invitations(tenant_id,actor,target,role,expires_at) "
            "VALUES(%s,%s,gen_random_uuid(),'member',now()-interval '1 minute')",
            (TENANT, OWNER),
        )
        database = scalar(db, "SELECT current_database()")
        db.commit()
        cursor.execute("SELECT * FROM quota_receipts WHERE day_utc=current_date-9 FOR UPDATE")
        with closing(connect(database)) as second:
            second.cursor().execute("SET LOCAL lock_timeout='1s'")
            result = sweep(second, 4)
            assert result["quota_receipts"] == result["quota_days"] == 1
            assert result["membership_invitations"] == 1
            second.rollback()
        db.rollback()
        result = sweep(db, 4)
        assert result["quota_receipts"] == result["quota_days"] == 2
        assert result["membership_invitations"] == 1
        assert scalar(db, "SELECT count(*) FROM quota_receipts") == 1
        assert scalar(db, "SELECT day_utc=current_date-7 FROM quota_days")
        for role in ("app", "dispatch", "analytics"):
            cursor.execute(f"SET LOCAL ROLE productivity_{role}")
            rejected(cursor, PURGE, (1,))
        cursor.execute("SET LOCAL ROLE productivity_privacy")
        for invalid in (None, 0, 10001):
            rejected(cursor, PURGE, (invalid,), "22023")


def test_watch_expiry_keeps_active_subscription_and_ledger():
    with operational_database() as db:
        watch(db, "put", RULE)
        complete(db)
        db.cursor().execute("UPDATE watch_inbox SET received_at=now()-interval '31 days'")
        assert sweep(db, 1)["watch_inbox"] == 1
        assert scalar(db, "SELECT count(*) FROM watch_subscriptions") == 1
        assert scalar(db, "SELECT count(*) FROM activity_events WHERE event_type='task_completed'")


def test_failed_self_request_stays_auditable_and_requires_a_fresh_request():
    with operational_database() as db:
        cursor = app_cursor(db)
        cursor.execute(REQUEST, (TENANT, MEMBER, MEMBER))
        previous = str(cursor.fetchone()[0])
        cursor.execute(REVOKE, (TENANT, OWNER, MEMBER))
        cursor.execute("SET ROLE productivity_privacy")
        db.commit()
        with pytest.raises(RuntimeError, match="subject erasure failed safely"):
            run_erasure(db, previous)
        cursor.execute("RESET ROLE")
        cursor.execute("SELECT status,failure_code FROM privacy_erasure_requests WHERE id=%s",
                       (previous,))
        assert tuple(cursor.fetchone()) == ("failed", "execution_failed")
        cursor.execute("SET LOCAL ROLE productivity_app")
        cursor.execute(REQUEST, (TENANT, OWNER, MEMBER))
        replacement = str(cursor.fetchone()[0])
        assert replacement != previous
        cursor.execute("SELECT tenant_actor_role(%s,%s)", (TENANT, MEMBER))
        assert cursor.fetchone()[0] is None
        cursor.execute("SET ROLE productivity_privacy")
        db.commit()
        assert run_erasure(db, replacement)["status"] == "completed"
        cursor.execute("RESET ROLE")
        cursor.execute("SELECT status FROM privacy_erasure_requests ORDER BY requested_at")
        assert [row[0] for row in cursor.fetchall()] == ["failed", "completed"]
        assert scalar(db, "SELECT count(*) FROM tenant_memberships WHERE subject_id=%s",
                      (MEMBER,)) == 0


def test_erasure_cascades_all_dependent_records_and_keeps_peer_and_other_tenant():
    second_tenant = "99999999-9999-4999-8999-999999999999"
    with operational_database() as db:
        cursor = app_cursor(db)
        cursor.execute("RESET ROLE")
        cursor.execute("INSERT INTO tenants(id, name) VALUES (%s, 'second')", (second_tenant,))
        cursor.execute(
            "INSERT INTO tenant_memberships(tenant_id, subject_id, role) VALUES "
            "(%s, %s, 'owner'), (%s, %s, 'member')",
            (second_tenant, OWNER, second_tenant, MEMBER),
        )
        tok_t, tok_s = "a" * 64, "b" * 64
        # Seed peer data in tenant A and member data in tenant B that must survive tenant A erasure.
        cursor.execute(
            "INSERT INTO tasks(title, tenant_id, created_by_subject_id) VALUES ('peer', %s, %s)",
            (TENANT, OWNER),
        )
        cursor.execute(
            "INSERT INTO notes(title, content, embedding, tenant_id, created_by_subject_id) "
            "VALUES ('other-tenant', 'keep', 'test-vector'::vector, %s, %s)",
            (second_tenant, MEMBER),
        )
        # Seed every user-scoped table for MEMBER in tenant A.
        cursor.execute(
            "INSERT INTO tasks(title, tenant_id, created_by_subject_id, "
            "analytics_tenant_token, analytics_subject_token) "
            "VALUES ('member-task', %s, %s, %s, %s) RETURNING id",
            (TENANT, MEMBER, tok_t, tok_s),
        )
        task_id = cursor.fetchone()[0]
        cursor.execute(
            "INSERT INTO notes(title, content, embedding, tenant_id, created_by_subject_id, "
            "analytics_tenant_token, analytics_subject_token) "
            "VALUES ('member-note', 'secret', 'test-vector'::vector, %s, %s, %s, %s)",
            (TENANT, MEMBER, tok_t, tok_s),
        )
        cursor.execute(
            "INSERT INTO events(title, date, time, tenant_id, created_by_subject_id, "
            "analytics_tenant_token, analytics_subject_token) "
            "VALUES ('member-event', current_date, '10:00', %s, %s, %s, %s)",
            (TENANT, MEMBER, tok_t, tok_s),
        )
        cursor.execute(
            "INSERT INTO watch_subscriptions(tenant_id, owner_id, source, zone, muted) "
            "VALUES (%s, %s, 'task', 'UTC', false)",
            (TENANT, MEMBER),
        )
        cursor.execute("UPDATE tasks SET status='done' WHERE id=%s", (task_id,))
        cursor.execute(
            "INSERT INTO scoped_memories(tenant_id, owner_id, topic, value, kind, source, "
            "expires_at) VALUES (%s, %s, 'timezone', 'UTC', 'fact', 'user_confirmed', "
            "now()+interval '7 days')",
            (TENANT, MEMBER),
        )
        cursor.execute(
            "INSERT INTO chat_sessions(tenant_id, owner_id, session_id) VALUES (%s, %s, 's1')",
            (TENANT, MEMBER),
        )
        cursor.execute(
            "INSERT INTO chat_events(tenant_id, owner_id, session_id, version, event) "
            "VALUES (%s, %s, 's1', 1, '{\"id\":\"e1\"}')",
            (TENANT, MEMBER),
        )
        cursor.execute(
            "INSERT INTO chat_state(tenant_id, owner_id, state) VALUES (%s, %s, '{\"k\":1}')",
            (TENANT, MEMBER),
        )
        cursor.execute(
            "INSERT INTO chat_artifacts(tenant_id, owner_id, scope, filename, version, part, "
            "metadata) VALUES (%s, %s, 's1', 'doc', 0, '{}', '{}')",
            (TENANT, MEMBER),
        )
        cursor.execute(
            "INSERT INTO task_goals(tenant_id, owner_id, source_request, outcome, task_ids, "
            "deadline, check_interval_seconds, max_checks) "
            "VALUES (%s, %s, 'req', 'out', %s, now()+interval '1 day', 60, 5) RETURNING goal_id",
            (TENANT, MEMBER, [task_id]),
        )
        goal_id = cursor.fetchone()[0]
        cursor.execute(
            "INSERT INTO task_goal_receipts(tenant_id, owner_id, request_key, goal_id, "
            "operation, payload, result) "
            "VALUES (%s, %s, gen_random_uuid(), %s, 'create', '{}', '{}')",
            (TENANT, MEMBER, goal_id),
        )
        cursor.execute(
            "INSERT INTO task_goal_notifications(goal_id, version, kind, done_count) "
            "VALUES (%s, 1, 'progress', 0)",
            (goal_id,),
        )
        cursor.execute(
            "INSERT INTO workflow_runs(goal_id, tenant_id, owner_id, max_parallel, max_attempts) "
            "VALUES (%s, %s, %s, 1, 1) RETURNING run_id",
            (goal_id, TENANT, MEMBER),
        )
        run_id = cursor.fetchone()[0]
        cursor.execute(
            "INSERT INTO workflow_steps(run_id, task_id, position, depends_on) "
            "VALUES (%s, %s, 1, '{}')",
            (run_id, task_id),
        )
        cursor.execute(
            "INSERT INTO workflow_receipts(run_id, request_key, operation, payload, response) "
            "VALUES (%s, gen_random_uuid(), 'workflow_start', '{}', '{}')",
            (run_id,),
        )
        cursor.execute(
            "INSERT INTO dispatch_jobs(goal_id, generation, workflow_id) VALUES (%s, 1, %s)",
            (goal_id, run_id),
        )
        cursor.execute(
            "INSERT INTO goal_reviews(tenant_id, owner_id, goal_id, request_key, revision, "
            "goal_version, deadline) VALUES (%s, %s, %s, gen_random_uuid(), 1, 1, "
            "now()+interval '1 day') RETURNING review_id",
            (TENANT, MEMBER, goal_id),
        )
        review_id = cursor.fetchone()[0]
        cursor.execute(
            "INSERT INTO review_observations(review_id, attempt, specialist, facts) "
            "VALUES (%s, 1, 'tasks', '{}')",
            (review_id,),
        )
        cursor.execute(
            "INSERT INTO create_receipts(tenant_id, owner_id, request_key, operation, "
            "fingerprint, resource_id) "
            "VALUES (%s, %s, gen_random_uuid(), 'create_task', decode(repeat('00',32),'hex'), %s)",
            (TENANT, MEMBER, task_id),
        )
        cursor.execute(
            "INSERT INTO action_approvals(tenant_id, owner_id, operation, ids, revisions) "
            "VALUES (%s, %s, 'delete_task', %s, ARRAY['1:1'])",
            (TENANT, MEMBER, [task_id]),
        )
        cursor.execute(
            "INSERT INTO calendar_revisions(tenant_id, owner_id) VALUES (%s, %s) "
            "ON CONFLICT DO NOTHING",
            (TENANT, MEMBER),
        )
        cursor.execute(
            "INSERT INTO calendar_bookings(tenant_id, owner_id, title, description, starts_at, "
            "zone_name, duration_minutes, preferences, calendar_revision) "
            "VALUES (%s, %s, 'study', 'd', now()+interval '1 day', 'UTC', 30, '{}', 0)",
            (TENANT, MEMBER),
        )
        cursor.execute(
            "INSERT INTO tenant_quotas(tenant_id) VALUES (%s) ON CONFLICT DO NOTHING", (TENANT,)
        )
        cursor.execute(
            "INSERT INTO quota_days(tenant_id, day_utc) VALUES (%s, current_date) "
            "ON CONFLICT DO NOTHING",
            (TENANT,),
        )
        cursor.execute(
            "INSERT INTO quota_receipts(tenant_id, owner_id, request_key, day_utc, kind, "
            "reserved, settled) VALUES (%s, %s, gen_random_uuid(), current_date, 'tool', 1, true)",
            (TENANT, MEMBER),
        )
        cursor.execute(
            "INSERT INTO membership_invitations(tenant_id, actor, target, role) VALUES "
            "(%s, %s, %s, 'member'), (%s, %s, gen_random_uuid(), 'member')",
            (TENANT, OWNER, MEMBER, TENANT, MEMBER),
        )
        cursor.execute("SET LOCAL ROLE productivity_app")
        cursor.execute(REQUEST, (TENANT, OWNER, MEMBER))
        req_a = str(cursor.fetchone()[0])
        cursor.execute("SET ROLE productivity_privacy")
        db.commit()
        assert run_erasure(db, req_a)["status"] == "completed"
        cursor.execute("RESET ROLE")

        for table in (
            "tasks", "notes", "events", "activity_events", "analytics_export_events",
            "chat_sessions", "chat_events", "chat_state", "chat_artifacts", "scoped_memories",
            "watch_subscriptions", "watch_inbox", "task_goals", "task_goal_receipts",
            "task_goal_notifications", "workflow_runs", "workflow_steps", "workflow_receipts",
            "dispatch_jobs", "task_wakeups", "goal_reviews", "review_observations",
            "create_receipts", "action_approvals", "calendar_revisions", "calendar_bookings",
            "quota_receipts", "membership_invitations",
        ):
            if table in {"workflow_steps", "workflow_receipts"}:
                count = scalar(db, f"SELECT count(*) FROM {table} WHERE run_id=%s", (run_id,))
            elif table in {"task_goal_notifications", "dispatch_jobs"}:
                count = scalar(db, f"SELECT count(*) FROM {table} WHERE goal_id=%s", (goal_id,))
            elif table == "review_observations":
                count = scalar(db, f"SELECT count(*) FROM {table} WHERE review_id=%s", (review_id,))
            elif table == "analytics_export_events":
                count = scalar(
                    db, "SELECT count(*) FROM analytics_export_events WHERE subject_token=%s",
                    (tok_s,),
                )
            elif table in {"tasks", "notes", "events"}:
                count = scalar(
                    db,
                    f"SELECT count(*) FROM {table} WHERE tenant_id=%s AND created_by_subject_id=%s",
                    (TENANT, MEMBER),
                )
            elif table == "activity_events":
                count = scalar(
                    db, "SELECT count(*) FROM activity_events WHERE tenant_id=%s AND subject_id=%s",
                    (TENANT, MEMBER),
                )
            elif table == "membership_invitations":
                count = scalar(
                    db,
                    "SELECT count(*) FROM membership_invitations "
                    "WHERE tenant_id=%s AND (actor=%s OR target=%s)",
                    (TENANT, MEMBER, MEMBER),
                )
            else:
                count = scalar(
                    db, f"SELECT count(*) FROM {table} WHERE tenant_id=%s AND owner_id=%s",
                    (TENANT, MEMBER),
                )
            assert count == 0, f"leftover rows in {table}"

        # Tenant A peer, tenant B membership, and global subject remain intact.
        assert scalar(db, "SELECT count(*) FROM tasks WHERE tenant_id=%s", (TENANT,)) == 1
        assert scalar(
            db, "SELECT count(*) FROM notes WHERE tenant_id=%s AND embedding IS NOT NULL",
            (second_tenant,),
        ) == 1
        assert scalar(db, "SELECT disabled_at IS NULL FROM subjects WHERE id=%s", (MEMBER,))

        # Erasing the last remaining membership anonymizes and disables the subject.
        cursor.execute("SET LOCAL ROLE productivity_app")
        cursor.execute(REQUEST, (second_tenant, OWNER, MEMBER))
        req_b = str(cursor.fetchone()[0])
        cursor.execute("SET ROLE productivity_privacy")
        db.commit()
        assert run_erasure(db, req_b)["status"] == "completed"
        cursor.execute("RESET ROLE")
        cursor.execute(
            "SELECT issuer, disabled_at IS NOT NULL FROM subjects WHERE id=%s", (MEMBER,)
        )
        assert tuple(cursor.fetchone()) == ("urn:productivity-intelligence:erased", True)
        assert scalar(db, "SELECT count(*) FROM notes WHERE tenant_id=%s", (second_tenant,)) == 0


def test_replayed_maintenance_preserves_live_preferences_and_younger_artifacts(monkeypatch):
    for name, value in (
        ("PRIVACY_BATCH_SIZE", "1"), ("PRIVACY_MAX_BATCHES", "2"),
        ("PRIVACY_RETENTION_DAYS", "90"), ("PSEUDONYMIZATION_KEY", "k" * 32),
    ):
        monkeypatch.setenv(name, value)
    with operational_database() as db:
        cursor = db.cursor()
        cursor.execute("SET TIME ZONE 'UTC'")
        cursor.execute(
            "INSERT INTO scoped_memories(tenant_id, owner_id, topic, value, kind, source, "
            "expires_at) VALUES (%s, %s, 'language', 'en', 'fact', 'user_confirmed', "
            "now()+interval '7 days')",
            (TENANT, OWNER),
        )
        cursor.execute(
            "INSERT INTO chat_sessions(tenant_id, owner_id, session_id, updated_at) "
            "VALUES (%s, %s, 'expired-parent', now()-interval '31 days')",
            (TENANT, OWNER),
        )
        cursor.execute(
            "INSERT INTO chat_artifacts(tenant_id, owner_id, scope, filename, version, part, "
            "metadata, created_at) "
            "VALUES (%s, %s, 'expired-parent', 'keep', 0, '{}', '{}', now())",
            (TENANT, OWNER),
        )
        cursor.execute("INSERT INTO tenant_quotas(tenant_id) VALUES (%s)", (TENANT,))
        cursor.execute(
            "INSERT INTO quota_days(tenant_id, day_utc) VALUES (%s, current_date-8)", (TENANT,)
        )
        cursor.execute(
            "INSERT INTO quota_receipts(tenant_id, owner_id, request_key, day_utc, kind, "
            "reserved, settled) SELECT %s, %s, gen_random_uuid(), current_date-8, 'tool', 0, true "
            "FROM generate_series(1, 2)",
            (TENANT, OWNER),
        )
        cursor.execute("SET ROLE productivity_privacy")
        db.commit()

        first = run_retention(db)
        assert first == {
            "exported": 0, "purged": 0, "batches": 0,
            "expired_state": 3, "state_batches": 2, "state_limit_reached": 1,
        }
        replay = run_retention(db)
        assert replay == {
            "exported": 0, "purged": 0, "batches": 0,
            "expired_state": 0, "state_batches": 1, "state_limit_reached": 0,
        }
        cursor.execute("RESET ROLE")
        assert scalar(db, "SELECT count(*) FROM scoped_memories") == 1
        assert scalar(db, "SELECT count(*) FROM chat_sessions") == 1
        assert scalar(db, "SELECT count(*) FROM chat_artifacts") == 1
        assert scalar(db, "SELECT count(*) FROM quota_receipts") == 0
        assert scalar(db, "SELECT count(*) FROM quota_days") == 0
