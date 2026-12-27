import json
from dataclasses import replace
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_dispatch_postgres import scan
from test_privacy_maintenance_postgres import sweep
from test_release_postgres import OWNER, TENANT, operational_database
from test_task_goals_postgres import call, key, plan, scalar, task

from pacetrellis import skills, skills_api
from pacetrellis.identity import RequestIdentity, identity_scope


def test_suggestions_are_read_only_and_launch_rejects_overrides(monkeypatch):
    app = FastAPI()
    app.include_router(skills_api.router)
    actor = RequestIdentity(UUID(TENANT), UUID(OWNER), "user", "issuer", "member")
    calls = []

    async def execute(op, body):
        calls.append((op, body))
        return {
            "skill": body["skill"], "goal_id": body["goal_id"],
            "version": 1, "steps": [{"task_id": 1}],
        }

    monkeypatch.setattr(
        skills_api,
        "settings",
        replace(skills_api.settings, auth_mode="identity_platform", app_mode="full"),
    )
    monkeypatch.setattr(skills_api, "execute", execute)
    client = TestClient(app)
    with identity_scope(actor):
        templates = client.get("/api/skills").json()["templates"]
        assert len(templates) == 2
        for independent in (True, False):
            suggestion = skills.propose_task_plan(independent)
            assert suggestion["skill"] == templates[int(independent)]["skill"]
            assert not suggestion["started"]
        assert not calls
        headers = {"Idempotency-Key": key()}
        request = {"goal_id": key(), "skill": "learning-sequence/v1"}
        for extra in ({"skill": "learning-sequence/v2"}, {"owner_id": OWNER}, {"steps": []}):
            assert client.post(
                "/api/skills/launch", json=request | extra, headers=headers
            ).status_code == 422
        assert not calls
        assert client.post("/api/skills/launch", json=request, headers=headers).status_code == 201
        assert calls == [("skill_launch", request | {"key": headers["Idempotency-Key"]})]
    with identity_scope(replace(actor, role="viewer")):
        assert client.get("/api/skills").status_code == 403


@pytest.mark.postgres
def test_templates_compile_owned_steps_and_only_privacy_expires_chat():
    with operational_database() as db:
        def launch(body):
            db.cursor().execute("SET LOCAL ROLE pacetrellis_app")
            value = scalar(
                db, "SELECT skill_command(%s,%s,'skill_launch',%s::jsonb)",
                (TENANT, OWNER, json.dumps(body)),
            )
            db.commit()
            return value

        a, b, c = task(db), task(db), task(db)
        for name, dependencies in (
            ("learning-sequence/v1", [[], [a], [b]]),
            ("parallel-review/v1", [[], [], [a, b]]),
        ):
            goal = call(db, "create", dict(plan(a, b, c), key=key()))
            request = {"goal_id": goal["goal_id"], "key": key(), "skill": name}
            result = launch(request)
            assert [s["depends_on"] for s in result["steps"]] == dependencies
            assert result["skill"] == name and launch(request) == result
            assert launch(dict(request, skill="unknown")) == {"error": "invalid"}
        db.cursor().execute(
            "INSERT INTO chat_sessions(tenant_id,owner_id,session_id,updated_at) "
            "VALUES (%s,%s,'expired',now()-interval '31 days')", (TENANT, OWNER)
        )
        db.commit()
        scan(db)
        assert scalar(db, "SELECT count(*) FROM chat_sessions") == 1
        assert sweep(db, 1)["chat_sessions"] == 1
        assert scalar(db, "SELECT count(*) FROM chat_sessions") == 0
        assert sweep(db, 1)["chat_sessions"] == 0
