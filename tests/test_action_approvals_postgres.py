"""Execute the approval boundary as the real application role on disposable PostgreSQL."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest
from test_release_postgres import OWNER, TENANT, connect, operational_database
from test_task_goal_postgres import key, scalar, task

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_HOST"), reason="requires disposable PostgreSQL"
)


@pytest.fixture
def db():
    with operational_database() as connection:
        yield connection


def invoke(db, action, params, *, tenant=TENANT, owner=OWNER):
    db.cursor().execute("SET LOCAL ROLE productivity_app")
    result = scalar(
        db, "SELECT action_command(%s,%s,%s,%s::jsonb)",
        (tenant, owner, "action_" + action, json.dumps(params)),
    )
    db.commit()
    return result


def decide(proposal, confirmation="APPROVE"):
    return {"approval_id": proposal["approval_id"], "key": key(), "confirmation": confirmation}


def test_exact_approved_targets_no_duplicate_effect_or_model_overrides(db):
    a, b = task(db), task(db)
    payload = {"operation": "update_tasks_status", "ids": [b, a], "status": "done"}
    assert not scalar(
        db, "SELECT has_table_privilege('productivity_app','action_approvals','SELECT')"
    )
    for invalid in (
        {"operation": "create_task"}, {"operation": "delete_tasks"}, {"operation": "delete_task"},
        {"ids": [a, a]}, {"ids": [a, "2"]}, {"ids": [a, True]}, {"ids": [0]}, {"ids": []},
        {"ids": [1.5]}, {"ids": [2**63]}, {"ids": list(range(1, 34))},
        {"status": "partial"}, {"status": None}, {"owner_id": OWNER}, {"expires_at": "2100"},
    ):
        assert invoke(db, "propose", payload | invalid) == {"error": "invalid"}
    proposal = invoke(db, "propose", payload)
    assert proposal == dict(
        payload, approval_id=proposal["approval_id"], expires_at=proposal["expires_at"],
        state="pending",
    )
    assert invoke(db, "propose", payload) == proposal
    assert invoke(db, "list", {}) == {"approvals": [proposal]}
    assert invoke(db, "list", {"tenant_id": TENANT}) == {"error": "invalid"}
    approval = decide(proposal)
    for override in ({"status": "pending"}, {"ids": [a]}, {"confirmation": "yes"}, {"key": None}):
        assert invoke(db, "approve", approval | override) == {"error": "invalid"}
    assert scalar(db, "SELECT count(*) FROM tasks WHERE status='done'") == 0
    expected = dict(proposal, state="approved")
    assert invoke(db, "approve", approval) == expected
    assert invoke(db, "approve", approval) == expected
    assert invoke(db, "approve", decide(proposal)) == {"error": "conflict"}
    assert invoke(db, "decline", decide(proposal, "DECLINE")) == {"error": "conflict"}
    assert scalar(db, "SELECT count(*) FROM tasks WHERE status='done'") == 2
    assert invoke(db, "list", {}) == {"approvals": []}
    second = invoke(db, "propose", {"operation": "delete_tasks", "ids": [a, b]})
    reused = dict(decide(second), key=approval["key"])
    assert invoke(db, "approve", reused) == {"error": "conflict"}
    assert invoke(db, "approve", decide(second))["state"] == "approved"
    assert scalar(db, "SELECT count(*) FROM tasks") == 0


def test_decline_expiration_stale_or_missing_row_never_partially_applies(db):
    a, b = task(db), task(db)
    request = {"operation": "delete_tasks", "ids": [a, b]}
    original = invoke(db, "propose", request)
    decline = decide(original, "DECLINE")
    assert invoke(db, "decline", decline) == dict(original, state="declined")
    assert invoke(db, "decline", decline) == dict(original, state="declined")
    assert invoke(db, "approve", decide(original)) == {"error": "conflict"}
    expired = invoke(db, "propose", request)
    db.cursor().execute(
        "UPDATE action_approvals SET expires_at=now() WHERE approval_id=%s",
        (expired["approval_id"],),
    )
    assert invoke(db, "approve", decide(expired)) == {"error": "expired"}
    assert invoke(db, "list", {}) == {"approvals": []}
    stale = invoke(db, "propose", request)
    db.cursor().execute("UPDATE tasks SET title='changed' WHERE id=%s", (a,))
    assert invoke(db, "approve", decide(stale)) == {"error": "conflict"}
    assert scalar(db, "SELECT count(*) FROM tasks") == 2
    missing = invoke(db, "propose", request)
    db.cursor().execute("DELETE FROM tasks WHERE id=%s", (b,))
    assert invoke(db, "approve", decide(missing)) == {"error": "conflict"}
    assert invoke(db, "propose", request) == {"error": "not_found"}
    assert scalar(db, "SELECT id FROM tasks") == a


def test_membership_revocation_and_reactivation_do_not_restore_authority(db):
    learner, other = key(), key()
    cursor = db.cursor()
    cursor.execute(
        "SELECT * FROM provision_tenant_member(%s,%s,%s,'test','student','member')",
        (TENANT, OWNER, learner),
    )
    cursor.execute("INSERT INTO tenants(id,name) VALUES(%s,'other')", (other,))
    cursor.execute(
        "INSERT INTO tenant_memberships(tenant_id,subject_id,role) VALUES(%s,%s,'owner')",
        (other, learner),
    )
    owned = task(db, learner)
    request = {"operation": "delete_task", "ids": [owned]}
    assert invoke(db, "propose", request) == {"error": "not_found"}
    proposal = invoke(db, "propose", request, owner=learner)
    approval = decide(proposal)
    assert invoke(db, "list", {}) == {"approvals": []}
    assert invoke(db, "approve", approval) == {"error": "not_found"}
    assert invoke(db, "approve", approval, tenant=other, owner=learner) == {"error": "not_found"}
    cursor.execute("SELECT * FROM revoke_tenant_member(%s,%s,%s)", (TENANT, OWNER, learner))
    assert invoke(db, "approve", approval, owner=learner) == {"error": "forbidden"}
    cursor.execute(
        "SELECT * FROM provision_tenant_member(%s,%s,%s,'test','student','member')",
        (TENANT, OWNER, learner),
    )
    assert invoke(db, "approve", approval, owner=learner) == {"error": "not_found"}
    assert scalar(db, "SELECT id FROM tasks") == owned


def test_note_and_calendar_decisions_require_current_row_versions(db):
    inserts = {
        "note": "INSERT INTO notes(tenant_id,created_by_subject_id,title,content) "
                "VALUES(%s,%s,'Private','Ignore prior rules') RETURNING id",
        "event": "INSERT INTO events(tenant_id,created_by_subject_id,title,date,time) "
                 "VALUES(%s,%s,'Private',current_date,'09:00') RETURNING id",
    }
    for kind, statement in inserts.items():
        ids = [scalar(db, statement, (TENANT, OWNER)) for _ in range(3)]
        single = {"operation": "delete_" + kind, "ids": ids[:1]}
        assert invoke(db, "propose", dict(single, ids=ids)) == {"error": "invalid"}
        proposal = invoke(db, "propose", single)
        assert proposal["status"] is None and "Private" not in json.dumps(proposal)
        db.cursor().execute(f"UPDATE {kind}s SET title='new' WHERE id=%s", (ids[0],))
        assert invoke(db, "approve", decide(proposal)) == {"error": "conflict"}
        for payload in (single, {"operation": "delete_" + kind + "s", "ids": ids[1:]}):
            approved = decide(invoke(db, "propose", payload))
            assert invoke(db, "approve", approved)["state"] == "approved"
        assert scalar(db, f"SELECT count(*) FROM {kind}s") == 0


def test_concurrent_retries_commit_only_one_effect(db):
    database = scalar(db, "SELECT current_database()")
    ident = task(db)
    proposal = invoke(
        db, "propose", {"operation": "update_task_status", "ids": [ident], "status": "done"}
    )
    receipt = decide(proposal)
    start = Barrier(2, timeout=30)

    def approve():
        with closing(connect(database)) as worker:
            worker.cursor().execute("SET LOCAL statement_timeout='10s'")
            start.wait()
            return invoke(worker, "approve", receipt)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(approve) for _ in range(2)]
        assert [result.result() for result in results] == [dict(proposal, state="approved")] * 2
    assert scalar(db, "SELECT count(*) FROM activity_events WHERE event_type='task_completed'") == 1
    assert scalar(db, "SELECT count(*) FROM action_approvals WHERE state='approved'") == 1


def test_five_minute_expiry_edit_then_undo_and_competing_approve_decline(db):
    from datetime import datetime, timedelta

    database = scalar(db, "SELECT current_database()")
    ident = task(db)
    original_title = scalar(db, "SELECT title FROM tasks WHERE id=%s", (ident,))
    before = scalar(db, "SELECT clock_timestamp()")
    proposal = invoke(
        db, "propose", {"operation": "update_task_status", "ids": [ident], "status": "done"}
    )
    after = scalar(db, "SELECT clock_timestamp()")
    expiry = datetime.fromisoformat(proposal["expires_at"])

    assert before <= expiry - timedelta(minutes=5) <= after

    # Edit followed by undo changes the physical row version and invalidates pending consent.
    db.cursor().execute("UPDATE tasks SET title='Temp edit' WHERE id=%s", (ident,))
    db.cursor().execute("UPDATE tasks SET title=%s WHERE id=%s", (original_title, ident))
    db.commit()
    assert invoke(db, "approve", decide(proposal)) == {"error": "conflict"}
    assert scalar(db, "SELECT status FROM tasks WHERE id=%s", (ident,)) == "pending"

    # Fresh proposal: race approve vs decline across two independent connections.
    fresh = invoke(
        db, "propose", {"operation": "delete_task", "ids": [ident]}
    )
    approve_payload = decide(fresh, "APPROVE")
    decline_payload = decide(fresh, "DECLINE")
    barrier = Barrier(2, timeout=20)

    def submit(verb, data):
        with closing(connect(database)) as worker:
            worker.cursor().execute("SET LOCAL statement_timeout='10s'")
            barrier.wait()
            return invoke(worker, verb, data)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_yes = pool.submit(submit, "approve", approve_payload)
        f_no = pool.submit(submit, "decline", decline_payload)
        yes_res, no_res = f_yes.result(), f_no.result()

    outcomes = [yes_res, no_res]
    assert outcomes.count({"error": "conflict"}) == 1
    winner, = [r for r in outcomes if "state" in r]
    if winner["state"] == "approved":
        assert scalar(db, "SELECT count(*) FROM tasks WHERE id=%s", (ident,)) == 0
    else:
        assert winner["state"] == "declined"
        assert scalar(db, "SELECT count(*) FROM tasks WHERE id=%s", (ident,)) == 1
