"""Exercise the same learner, private notes, consent and revocation across HTTP and SQL."""

import json
import os
from pathlib import Path
from uuid import UUID

import pytest
import yaml
from test_dispatch_postgres import scan
from test_memory_postgres import SAVE, command
from test_release_postgres import OWNER, TENANT, operational_database
from test_task_goal_postgres import http_client, key, plan, scalar, task

from productivity_intelligence import (
    booking_api,
    context_api,
    identity,
    learning_api,
    runtime_store,
    workflows,
)
from productivity_intelligence.skills import propose_task_plan

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_HOST"), reason="requires disposable PostgreSQL"
)


def bind_tools(monkeypatch, db):
    """Keep actual SQL and parameter ordering. Substitute only the private transport."""
    tools = yaml.safe_load(Path("mcp_toolbox/tools.yaml").read_text(encoding="utf-8"))["tools"]

    def query(name, **params):
        names = [p["name"] for p in tools[name]["parameters"]]
        sql = tools[name]["statement"]
        for i in range(1, len(names) + 1):
            sql = sql.replace(f"${i}", "%s")
        cursor = db.cursor()
        cursor.execute("SET LOCAL ROLE productivity_app")
        cursor.execute(sql, tuple(params[n] for n in names))
        fields = [column[0] for column in cursor.description]
        rows = [dict(zip(fields, row, strict=True)) for row in cursor.fetchall()]
        for row in rows:
            if isinstance(row.get("claim_id"), UUID):
                row["claim_id"] = str(row["claim_id"])
        db.commit()
        return rows

    def tool(name):
        def invoke(**params):
            rows = query(name, **params)
            if params["operation"] == "learning_inputs":
                # Pin the planner at Monday 08:00 IST. SQL still checks real expiry,
                # membership and calendar revisions at proposal and decision time.
                facts = json.loads(rows[0]["result"])
                if "now" in facts:
                    facts["now"] = "2030-01-07T08:00:00+05:30"
                    rows[0]["result"] = json.dumps(facts)
            return json.dumps(rows)
        return invoke

    monkeypatch.setattr(identity.membership_store, "_invoke", query)
    monkeypatch.setattr(runtime_store, "_tool", tool)


def test_three_exercises_by_friday(monkeypatch):
    with operational_database() as db:
        learner, other = key(), key()
        cursor = db.cursor()
        cursor.execute(
            "SELECT * FROM provision_tenant_member(%s,%s,%s,'test','learner','member')",
            (TENANT, OWNER, learner),
        )
        cursor.execute("INSERT INTO tenants(id,name) VALUES (%s,'Other')", (other,))
        cursor.execute(
            "INSERT INTO tenant_memberships(tenant_id,subject_id,role) VALUES (%s,%s,'owner')",
            (other, learner),
        )
        ids = [task(db, learner, name) for name in ("Sharding", "Caching", "Replication")]
        cursor.execute(
            "INSERT INTO notes(tenant_id,created_by_subject_id,title,content) "
            "VALUES (%s,%s,'Sharding','Choose a partition key')", (TENANT, learner),
        )
        command(db, "memory_save", dict(SAVE, topic="timezone", value="Asia/Kolkata"),
                user=learner)
        client = http_client(monkeypatch, scalar(db, "SELECT current_database()"),
                             fake_membership=False)
        for module in (context_api, learning_api, booking_api, workflows):
            monkeypatch.setattr(module, "settings", identity.settings)
        bind_tools(monkeypatch, db)
        def signed(tenant, user, uid, role):
            grant = identity.membership_store.session_grant(
                tenant_id=UUID(tenant), subject_id=UUID(user), issuer="test", external_subject=uid,
            )
            return identity.RequestIdentity(
                UUID(tenant), UUID(user), uid, "test", role, claimed_role=role,
                claim_id=grant.claim_id, authenticated_at=grant.valid_since,
            )

        principals = {
            "test": signed(TENANT, learner, "learner", "member"),
            "peer": signed(TENANT, OWNER, "owner", "owner"),
            "other": signed(other, learner, "learner", "owner"),
        }
        monkeypatch.setattr(identity._verifier, "verify", principals.__getitem__)
        search = "/api/context/search"
        query = {"query": "Sharding"}
        matches = client.post(search, json=query).json()["matches"]
        assert len(matches) == 1 and "partition key" in matches[0]["excerpt"]
        assert not propose_task_plan(independent_steps=False)["started"]
        body = dict(plan(*ids), deadline="2030-01-11T18:00:00+05:30", source_request=(
            "Help me finish three system-design exercises by next Friday. Find my notes on "
            "the first topic, create a plan and show me an available study slot. "
            "Book it only after I approve the exact time."
        ))
        goals = "/api/task-goals"
        goal = client.post(goals, json=body, headers={"Idempotency-Key": key()}).json()
        scope = {"goal_id": goal["goal_id"]}
        steps = [{"task_id": t, "depends_on": ids[max(0, i-1):i]} for i, t in enumerate(ids)]
        run = client.post("/api/workflows", json=dict(scope, steps=steps),
                          headers={"Idempotency-Key": key()})
        assert run.status_code == 201, run.text
        preview = client.post("/api/learning/plan", json=scope).json()
        assert [s["task_id"] for s in preview["slots"]] == ids
        assert preview["slots"][0]["start"] == "2030-01-07T09:00:00+05:30"
        assert preview["timezone"] == "Asia/Kolkata"

        def offer(index):
            slot = preview["slots"][index]
            payload = {field: slot[field] for field in ("title", "task_id", "start")}
            payload.update(scope, version=preview["version"], timezone=preview["timezone"])
            result = client.post("/api/bookings/study", json=payload)
            assert result.status_code == 200, result.text
            return "/api/bookings/" + result.json()["booking_id"] + "/approve"

        approve = offer(0)
        assert scalar(db, "SELECT count(*) FROM events") == 0
        decision = {"confirmation": "BOOK_EVENT"}
        for name in ("peer", "other"):
            auth = {"Authorization": f"Bearer {name}"}
            assert client.post(search, json=query, headers=auth).json() == {"matches": []}
            assert client.get(goals + "/" + goal["goal_id"], headers=auth).status_code == 404
            assert client.get("/api/bookings", headers=auth).json() == {"bookings": []}
            denial = client.post(approve, json=decision, headers=auth | {"Idempotency-Key": key()})
            assert denial.status_code == 404
        headers = {"Idempotency-Key": key()}
        original = client.post(approve, json=decision, headers=headers)
        assert original.status_code == 200 and original.json()["state"] == "approved"
        assert client.post(approve, json=decision, headers=headers).json() == original.json()
        pending = offer(1)
        cursor.execute("SELECT * FROM revoke_tenant_member(%s,%s,%s)", (TENANT, OWNER, learner))
        db.commit()
        denied = client.post(pending, json=decision, headers={"Idempotency-Key": key()})
        assert denied.status_code == 403
        assert scalar(db, "SELECT count(*) FROM events") == 1
        assert scan(db) == []
        client.close()
