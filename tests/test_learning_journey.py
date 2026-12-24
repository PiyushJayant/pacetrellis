"""Exercise the same learner, private notes, consent and revocation across HTTP and SQL."""

import json
import os
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
import yaml
from test_dispatch_postgres import scan
from test_memory_postgres import SAVE, command
from test_release_postgres import OWNER, TENANT, operational_database
from test_task_goal_postgres import http_client, key, plan, scalar, task

from productivity_intelligence import (
    action_api,
    analytics_tools,
    booking_api,
    context_api,
    identity,
    learning_api,
    runtime_store,
    session_api,
    workflows,
)
from productivity_intelligence.identity_provider import BINDING, Tokens
from productivity_intelligence.skills import propose_task_plan

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_HOST"), reason="requires disposable PostgreSQL"
)


def bind_tools(monkeypatch, db):
    """Keep actual SQL and parameter ordering. Substitute only the private transport."""
    import threading

    tools = yaml.safe_load(Path("mcp_toolbox/tools.yaml").read_text(encoding="utf-8"))["tools"]
    lock = threading.Lock()

    def query(name, **params):
        names = [p["name"] for p in tools[name]["parameters"]]
        sql = tools[name]["statement"]
        for i in range(1, len(names) + 1):
            sql = sql.replace(f"${i}", "%s")
        with lock:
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


def sign_in_learner(monkeypatch, client, other):
    """Substitute the password and signed-token provider, keeping SQL grant checks."""
    settings = replace(identity.settings, identity_platform_web_api_key="synthetic")
    monkeypatch.setattr(session_api, "settings", settings)
    accounts = {
        "learner": (TENANT, "learner"), "peer": (TENANT, "peer"), "other": (other, "learner"),
    }
    signed = {}
    for token, (tenant, uid) in accounts.items():
        grant = identity.membership_store.session_grant(
            tenant_id=UUID(tenant), subject_id=identity.derive_subject_id("test", uid),
            issuer="test", external_subject=uid,
        )
        claims = {settings.identity_tenant_claim: tenant, settings.identity_role_claim: grant.role}
        if grant.claim_id:
            claims[BINDING] = str(grant.claim_id)
        signed[token] = identity.Principal("test", uid, grant.valid_since, claims)

    def exchange(email, password):
        assert (email, password) == ("learner@example.invalid", "synthetic")
        return Tokens("learner", "rotate", 3600)

    monkeypatch.setattr(session_api.provider, "sign_in", exchange)
    monkeypatch.setattr(identity._verifier, "principal", lambda token, **_: signed[token])
    client.headers.pop("Authorization")
    assert client.get("/auth/me").status_code == 401
    result = client.post("/auth/sign-in", json={
        "email": "learner@example.invalid", "password": "synthetic",
    })
    assert result.status_code == 200 and result.json()["tenant_id"] == TENANT
    client.headers["Authorization"] = "Bearer " + result.json()["id_token"]


def bind_federation(monkeypatch, db):
    """Execute the generated remote SQL using only the actual tool's bound parameters."""
    from setup import bigquery_setup

    settings = replace(
        identity.settings, analytics_backend="federated", default_timezone="Asia/Kolkata",
    )
    monkeypatch.setattr(analytics_tools, "settings", settings)
    dataset = f"{settings.google_cloud_project}.{settings.bigquery_dataset}"
    procedure = bigquery_setup.render_procedure_sql(
        settings.google_cloud_project, settings.bigquery_dataset, "alloydb",
        settings.bigquery_analytics_procedure, settings.default_timezone, 730, 730,
    )
    template = procedure.split('SET remote_sql = FORMAT("""')[1].split('"""')[0]
    period = procedure.split("SET period_expression =", 1)[1].split('"')[1]
    calls = []
    remote_queries = []

    def remote(index):
        cursor = db.cursor()
        cursor.execute("SET LOCAL ROLE productivity_analytics")
        cursor.execute(remote_queries[index])
        fields = [column[0] for column in cursor.description]
        rows = [dict(zip(fields, row, strict=True)) for row in cursor.fetchall()]
        db.commit()
        return rows

    def query(sql, *, job_config, location, job_retry):
        assert sql == (
            f"CALL `{dataset}.{settings.bigquery_analytics_procedure}`"
            "(@start_date, @end_date, @grain, @tenant_id, @subject_id)"
        )
        assert location == settings.region and job_retry is None
        args = {param.name: param.value for param in job_config.query_parameters}
        assert args["grain"] == "day"
        tenant, subject = str(UUID(args["tenant_id"])), str(UUID(args["subject_id"]))
        start = date.fromisoformat(str(args["start_date"]))
        end = date.fromisoformat(str(args["end_date"])) + timedelta(days=1)
        calls.append((tenant, subject))
        remote_queries.append(template % (start, end, period, tenant, subject, "YYYY-MM-DD"))
        rows = remote(-1)
        return SimpleNamespace(result=lambda **_: rows)

    monkeypatch.setattr(
        analytics_tools.bigquery, "Client", lambda **_: SimpleNamespace(query=query),
    )
    return calls, remote


def bind_tool_runner(monkeypatch, task_id, today):
    """Replace model routing only. The actual ADK /run endpoint supplies caller identity."""
    from google.adk.cli.adk_web_server import AdkWebServer
    from google.adk.events.event import Event
    from google.genai import types

    class Runner:
        async def run_async(self, **kwargs):
            name = kwargs["new_message"].parts[0].text
            if name == "update_task_status":
                data = await action_api.intercept_mutations(
                    SimpleNamespace(name=name), {"task_id": task_id, "status": "done"}, None,
                )
            else:
                assert name == "get_productivity_trends"
                data = json.loads(analytics_tools.get_productivity_trends(today, today, "day"))
            yield Event(author="assistant", content=types.Content(
                role="user", parts=[types.Part.from_function_response(name=name, response=data)],
            ))

    async def runner(self, app_name):
        assert app_name == "productivity_intelligence"
        return Runner()

    monkeypatch.setattr(AdkWebServer, "get_runner_async", runner)


def test_complete_authenticated_journey_and_report_separation(monkeypatch):

    from productivity_intelligence import review_api

    with operational_database() as db:
        learner = str(identity.derive_subject_id("test", "learner"))
        peer = str(identity.derive_subject_id("test", "peer"))
        other = key()
        cursor = db.cursor()
        for subject, uid in ((learner, "learner"), (peer, "peer")):
            cursor.execute(
                "SELECT * FROM provision_tenant_member(%s,%s,%s,'test',%s,'member')",
                (TENANT, OWNER, subject, uid),
            )
        cursor.execute("INSERT INTO tenants(id,name) VALUES(%s,'Other')", (other,))
        cursor.execute(
            "INSERT INTO tenant_memberships(tenant_id,subject_id,role) VALUES(%s,%s,'owner')",
            (other, learner),
        )
        command(db, "memory_save", dict(SAVE, topic="timezone", value="Asia/Kolkata"),
                user=learner)
        db.commit()

        verify = identity._verifier.verify
        client = http_client(monkeypatch, scalar(db, "SELECT current_database()"),
                             fake_membership=False)
        monkeypatch.setattr(identity._verifier, "verify", verify)
        for module in (action_api, review_api, context_api, learning_api, booking_api, workflows):
            monkeypatch.setattr(module, "settings", identity.settings)
        bind_tools(monkeypatch, db)

        # 1. Exchange synthetic credentials before the first authenticated request.
        sign_in_learner(monkeypatch, client, other)
        me = client.get("/auth/me")
        assert me.status_code == 200 and me.json()["subject_id"] == learner

        # 2. Task + note creation via /api/creations with lost-response retry.
        create_key = key()
        batch_body = {"items": [
            {"operation": "create_task", "args": {
                "title": "Partitioning", "description": "Study hash vs range",
                "priority": "high", "due_date": "2030-01-11", "due_at": "",
            }},
            {"operation": "create_note", "args": {
                "title": "Partition notes", "content": "Consistent hashing ring",
                "tags": "systems",
            }},
        ]}
        created = client.post(
            "/api/creations", json=batch_body, headers={"Idempotency-Key": create_key},
        )
        assert created.status_code == 200, created.text
        replayed = client.post(
            "/api/creations", json=batch_body, headers={"Idempotency-Key": create_key},
        )
        assert replayed.status_code == 200 and replayed.json()["replayed"] is True
        assert replayed.json()["items"] == created.json()["items"]
        task_id = created.json()["items"][0]["id"]

        # 3. Context retrieval.
        found = client.post("/api/context/search", json={"query": "Consistent hashing"})
        assert found.status_code == 200 and len(found.json()["matches"]) == 1

        # 4. Goal launch + review (start + advance).
        goal = client.post(
            "/api/task-goals",
            json=dict(plan(task_id), deadline="2030-01-11T18:00:00+05:30"),
            headers={"Idempotency-Key": key()},
        ).json()
        scope = {"goal_id": goal["goal_id"]}
        rev_key = key()
        rev = client.post("/api/reviews", json=scope, headers={"Idempotency-Key": rev_key})
        assert rev.status_code == 201, rev.text
        rev_id = rev.json()["review_id"]
        done_rev = client.post(f"/api/reviews/{rev_id}/advance")
        assert done_rev.status_code == 200 and done_rev.json()["state"] == "completed"

        # 5. Read-only schedule preview, study booking proposal & approve + retry.
        preview = client.post("/api/learning/plan", json=scope).json()
        assert scalar(db, "SELECT count(*) FROM events") == 0
        slot = preview["slots"][0]
        proposal = client.post("/api/bookings/study", json={
            **scope, "version": preview["version"], "timezone": preview["timezone"],
            "task_id": slot["task_id"], "title": slot["title"], "start": slot["start"],
        })
        assert proposal.status_code == 200, proposal.text
        book_url = f"/api/bookings/{proposal.json()['booking_id']}/approve"
        book_key = key()
        booked = client.post(
            book_url, json={"confirmation": "BOOK_EVENT"}, headers={"Idempotency-Key": book_key},
        )
        assert booked.status_code == 200 and booked.json()["state"] == "approved"
        assert client.post(
            book_url, json={"confirmation": "BOOK_EVENT"}, headers={"Idempotency-Key": book_key},
        ).json() == booked.json()

        # 6. Propose the mutation through the authenticated specialist callback.
        today = scalar(db, "SELECT (now() AT TIME ZONE 'Asia/Kolkata')::date").isoformat()
        bind_tool_runner(monkeypatch, task_id, today)
        report_calls, replay_remote = bind_federation(monkeypatch, db)

        def invoke(name, *, user=learner, headers=None, denied=False):
            result = client.post("/run", headers=headers, json={
                "appName": "productivity_intelligence", "userId": user, "sessionId": "journey",
                "newMessage": {"role": "user", "parts": [{"text": name}]},
            })
            if denied:
                assert result.status_code == 403
                return None
            assert result.status_code == 200, result.text
            receipt = result.json()[0]["content"]["parts"][0]["functionResponse"]
            assert receipt["name"] == name
            return receipt["response"]

        pending = invoke("update_task_status")
        assert pending["status"] == "approval_required"
        approval = pending["proposal"]
        assert approval["ids"] == [task_id] and approval["status"] == "done"
        assert scalar(db, "SELECT status FROM tasks WHERE id=%s", (task_id,)) == "pending"
        approve_url = f"/api/approvals/{approval['approval_id']}/approve"
        app_key = key()
        completed = client.post(
            approve_url, json={"confirmation": "APPROVE"}, headers={"Idempotency-Key": app_key},
        )
        assert completed.status_code == 200 and completed.json()["state"] == "approved"
        assert scalar(db, "SELECT status FROM tasks WHERE id=%s", (task_id,)) == "done"

        # 7. Personal report distinguishes excluded smoke records from learner records.
        cursor.execute(
            "INSERT INTO activity_events(entity_type,entity_id,event_type,occurred_at,"
            "tenant_id,subject_id,is_synthetic,topic_id) "
            "VALUES('task', 999999, 'task_completed', now(), %s, %s, true, 'uncategorized')",
            (TENANT, learner),
        )
        db.commit()
        report = invoke("get_productivity_trends")
        assert report_calls == [(TENANT, learner)]
        assert report["scope"] == "own_activity" and report["reporting_timezone"] == "Asia/Kolkata"
        assert report["rows"] == [{
            "period": today, "total_tasks": 1, "completed_tasks": 1, "pending_tasks": 0,
            "in_progress_tasks": 0, "completion_rate": 1.0, "tasks_created": 1,
            "tasks_completed": 1, "notes_created": 1, "events_scheduled": 1,
        }]

        # 8. Peer and other tenant denied on every scoped endpoint.
        for bearer, tenant_id, subject in (("peer", TENANT, peer), ("other", other, learner)):
            auth = {"Authorization": f"Bearer {bearer}"}
            private = invoke("get_productivity_trends", user=subject, headers=auth)
            assert private["rows"] == []
            assert report_calls[-1] == (tenant_id, subject)
            assert client.post(
                "/api/context/search", json={"query": "Consistent hashing"}, headers=auth,
            ).json() == {"matches": []}
            assert client.get(f"/api/task-goals/{goal['goal_id']}", headers=auth).status_code == 404
            assert client.get(f"/api/reviews/{rev_id}", headers=auth).status_code == 404
            assert client.get("/api/bookings", headers=auth).json() == {"bookings": []}
            assert client.post(
                approve_url, json={"confirmation": "APPROVE"},
                headers=auth | {"Idempotency-Key": key()},
            ).status_code == 404
            assert client.post(
                book_url, json={"confirmation": "BOOK_EVENT"},
                headers=auth | {"Idempotency-Key": key()},
            ).status_code == 404

        # 9. Revoked learner denied on every endpoint and excluded from personal report.
        cursor.execute("RESET ROLE")
        cursor.execute("SELECT * FROM revoke_tenant_member(%s,%s,%s)", (TENANT, OWNER, learner))
        db.commit()
        assert client.post(
            "/api/creations", json=batch_body, headers={"Idempotency-Key": create_key},
        ).status_code == 403
        assert client.get(f"/api/task-goals/{goal['goal_id']}").status_code == 403
        assert client.get(f"/api/reviews/{rev_id}").status_code == 403
        assert client.post(
            approve_url, json={"confirmation": "APPROVE"}, headers={"Idempotency-Key": app_key},
        ).status_code == 403
        assert client.post(
            book_url, json={"confirmation": "BOOK_EVENT"}, headers={"Idempotency-Key": book_key},
        ).status_code == 403
        invoke("get_productivity_trends", denied=True)
        assert report_calls == [(TENANT, learner), (TENANT, peer), (other, learner)]
        # The original learner's captured SQL must also enforce the revocation.
        assert replay_remote(0) == []
        client.close()
