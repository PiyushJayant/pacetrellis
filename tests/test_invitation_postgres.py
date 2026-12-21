"""Permissioned invite and stale-session checks against a disposable database."""

import json
import os
import re
import time
import uuid
from dataclasses import replace
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_membership_postgres import ADMIN, MEMBER, OTHER, PROVISION, REVOKE, UPDATE, rejected
from test_release_postgres import OWNER, TENANT, operational_database
from test_task_goal_postgres import scalar

from productivity_intelligence import identity, session_api, tenant_admin
from productivity_intelligence.identity_provider import Tokens, provider
from productivity_intelligence.membership import membership_store

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_HOST"), reason="requires disposable PostgreSQL"
)

COMMAND = "SELECT invitation_command(%s, %s::jsonb)"
PROFILE = "SELECT * FROM authorize_session(%s, %s, 'test', 'member')"


def issue(actor=OWNER, role="member"):
    return "issue", json.dumps(
        dict(tenant_id=TENANT, actor=actor, target=MEMBER, role=role)
    )


def claim(invite, target=MEMBER):
    return dict(invitation_id=invite["invitation_id"], target=target,
                issuer="test", external_subject="member")


def test_interrupted_invite_is_inert_and_retried_acceptance_is_single_use():
    with operational_database() as db:
        cursor = db.cursor()
        cursor.execute("SET LOCAL ROLE productivity_app")
        rejected(cursor, "SELECT * FROM membership_invitations", ())
        invite = scalar(db, COMMAND, issue())
        identity = claim(invite)
        rejected(cursor, COMMAND, ("prepare", json.dumps(claim(invite, OTHER))))
        for _ in range(2):
            plan = scalar(db, COMMAND, ("prepare", json.dumps(identity)))
            assert plan["tenant_id"] == TENANT and plan["role"] == "member"
            cursor.execute(PROFILE, (TENANT, MEMBER))
            assert not cursor.fetchall()
        wrong = {**identity, "tenant_id": OTHER, "role": "member"}
        rejected(cursor, COMMAND, ("accept", json.dumps(wrong)))
        accepted = scalar(db, "SELECT ceil(extract(epoch FROM clock_timestamp()))::bigint")
        old = {**identity, **plan, "authenticated_at": accepted - 60}
        rejected(cursor, COMMAND, ("accept", json.dumps(old)))
        params = ("accept", json.dumps({**identity, **plan, "authenticated_at": accepted}))
        assert scalar(db, COMMAND, params)["status"] == "active"
        rejected(cursor, COMMAND, params)
        cursor.execute(PROFILE, (TENANT, MEMBER))
        role, binding, cutoff = cursor.fetchone()
        assert role == "member" and str(binding) == invite["invitation_id"] and cutoff == accepted
        rejected(cursor, COMMAND, issue())
        cursor.execute(UPDATE, (TENANT, OWNER, MEMBER, "viewer"))
        cursor.execute(PROFILE, (TENANT, MEMBER))
        viewer = cursor.fetchone()
        assert viewer[0] == "viewer" and viewer[1] != binding
        cursor.execute(REVOKE, (TENANT, OWNER, MEMBER))
        cursor.execute(PROFILE, (TENANT, MEMBER))
        assert not cursor.fetchall()
        cursor.execute(PROVISION, (TENANT, OWNER, MEMBER, "member", "member"))
        cursor.execute(PROFILE, (TENANT, MEMBER))
        assert cursor.fetchone()[1] not in (binding, viewer[1])


def test_invites_cannot_survive_expiry_replacement_or_loss_of_authority():
    with operational_database() as db:
        cursor = db.cursor()
        cursor.execute("SET LOCAL ROLE productivity_dispatch")
        rejected(cursor, COMMAND, issue())
        rejected(cursor, PROFILE, (TENANT, MEMBER))
        cursor.execute("SET LOCAL ROLE productivity_app")
        cursor.execute(PROVISION, (TENANT, OWNER, ADMIN, "admin", "admin"))
        rejected(cursor, COMMAND, issue(ADMIN, "owner"))
        first = scalar(db, COMMAND, issue(ADMIN))
        second = scalar(db, COMMAND, issue(ADMIN))
        rejected(cursor, COMMAND, ("prepare", json.dumps(claim(first))))
        cursor.execute("RESET ROLE")
        cursor.execute("UPDATE membership_invitations SET expires_at=clock_timestamp()")
        cursor.execute("SET LOCAL ROLE productivity_app")
        rejected(cursor, COMMAND, ("prepare", json.dumps(claim(second))))
        third = scalar(db, COMMAND, issue(ADMIN))
        identity = claim(third)
        plan = scalar(db, COMMAND, ("prepare", json.dumps(identity)))
        cursor.execute(REVOKE, (TENANT, OWNER, ADMIN))
        rejected(cursor, COMMAND, ("accept", json.dumps({**identity, **plan})))
        fourth = scalar(db, COMMAND, issue())
        cancel = {"invitation_id": fourth["invitation_id"], "tenant_id": TENANT, "actor": OWNER}
        mismatch = {**cancel, "tenant_id": str(uuid.uuid4())}
        rejected(cursor, COMMAND, ("cancel", json.dumps(mismatch)))
        assert scalar(db, COMMAND, ("cancel", json.dumps(cancel)))["status"] == "cancelled"
        rejected(cursor, COMMAND, ("prepare", json.dumps(claim(fourth))))


def test_http_invitation_through_toolbox_sql_and_revoked_session(monkeypatch):
    settings = replace(
        identity.settings, auth_mode="identity_platform", identity_platform_web_api_key="test-key",
    )
    for module in (identity, session_api, tenant_admin):
        monkeypatch.setattr(module, "settings", settings)
    issuer = f"https://securetoken.google.com/{settings.identity_platform_project_id}"
    actor = str(identity.derive_subject_id(issuer, "inviter"))
    accounts = {
        "inviter": {"app_tenant_id": TENANT, "app_role": "owner"},
        "recipient": {},
    }
    auth_time = int(time.time()) + 10
    tools = yaml.safe_load(Path("mcp_toolbox/tools.yaml").read_text())["tools"]
    with operational_database() as db:
        db.cursor().execute(
            "INSERT INTO subjects(id,issuer,external_subject) VALUES(%s,%s,'inviter')",
            (actor, issuer),
        )
        accounts["inviter"]["app_membership_id"] = str(scalar(
            db, "INSERT INTO tenant_memberships(tenant_id,subject_id,role) "
            "VALUES(%s,%s,'owner') RETURNING claim_id", (TENANT, actor),
        ))
        db.commit()

        def tool(name):
            spec = tools[name]
            statement = re.sub(r"\$\d+", "%s", spec["statement"])

            def call(**fields):
                cursor = db.cursor()
                try:
                    cursor.execute("SET LOCAL ROLE productivity_app")
                    args = tuple(fields[p["name"]] for p in spec["parameters"])
                    cursor.execute(statement, args)
                    keys = [column[0] for column in cursor.description]
                    rows = [dict(zip(keys, row, strict=True)) for row in cursor.fetchall()]
                    db.commit()
                    return json.dumps(rows, default=str)
                except Exception:
                    db.rollback()
                    raise

            return call

        def verify(uid, *_args, **_kwargs):
            return {"iss": issuer, "sub": uid, "auth_time": auth_time, **accounts[uid]}

        monkeypatch.setattr(membership_store, "_tool", tool)
        monkeypatch.setattr(identity.id_token, "verify_firebase_token", verify)
        monkeypatch.setattr(provider, "account", lambda uid, _: accounts[uid].copy())
        monkeypatch.setattr(provider, "set_claims", lambda uid, data: accounts.update({uid: data}))
        pair = Tokens("recipient", "refresh", 3600)
        monkeypatch.setattr(provider, "sign_in", lambda *_: pair)
        monkeypatch.setattr(provider, "refresh", lambda _: pair)
        app = FastAPI()
        app.middleware("http")(identity.identity_middleware)
        app.include_router(session_api.router)
        app.include_router(tenant_admin.router)
        client = TestClient(app)
        bearer = {"Authorization": "Bearer inviter"}
        invitation = client.post(
            "/api/tenant/invitations", json={"external_subject": "recipient"}, headers=bearer,
        )
        assert invitation.status_code == 201
        login = {"email": "recipient@example.invalid", "password": "synthetic"}
        assert client.post("/auth/sign-in", json=login).status_code == 401
        login["invitation_id"] = invitation.json()["invitation_id"]
        session = client.post("/auth/sign-in", json=login)
        assert session.status_code == 200
        subject = session.json()["subject_id"]
        assert subject == str(identity.derive_subject_id(issuer, "recipient"))
        refresh = {"refresh_token": "refresh"}
        assert client.post("/auth/refresh", json=refresh).status_code == 200
        revoked = client.delete(f"/api/tenant/members/{subject}?confirm=true", headers=bearer)
        assert revoked.status_code == 200
        assert client.post("/auth/refresh", json=refresh).status_code == 403
        assert client.post("/auth/sign-in", json=login).status_code == 409
