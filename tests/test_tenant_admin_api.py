from __future__ import annotations

import uuid
from dataclasses import replace
from functools import partial

import pytest

from pacetrellis import tenant_admin_api
from pacetrellis.identity import derive_subject_id

TENANT_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")
ACTOR_ID = uuid.UUID("22222222-2222-4222-8222-222222222222")
TARGET_ID = uuid.UUID("33333333-3333-4333-8333-333333333333")


@pytest.fixture(autouse=True)
def identity_platform_mode(monkeypatch):
    monkeypatch.setattr(
        tenant_admin_api,
        "settings",
        replace(tenant_admin_api.settings, auth_mode="identity_platform"),
    )


@pytest.fixture
def client_for_role(identity_client):
    return partial(
        identity_client, tenant_admin_api.router, tenant_id=TENANT_ID, subject_id=ACTOR_ID,
        role="owner",
    )


def test_tenant_admin_is_disabled_without_identity_platform(monkeypatch, client_for_role):
    monkeypatch.setattr(
        tenant_admin_api,
        "settings",
        replace(tenant_admin_api.settings, auth_mode="disabled"),
    )
    assert client_for_role().get("/api/tenant/members").status_code == 403


def test_member_provisioning_derives_target_and_never_accepts_tenant(monkeypatch, client_for_role):
    captured = {}

    def provision(**kwargs):
        captured.update(kwargs)
        return {"subject_id": str(kwargs["target_subject_id"]), "status": "active"}

    monkeypatch.setattr(tenant_admin_api.membership_store, "provision_member", provision)
    response = client_for_role().post(
        "/api/tenant/members",
        json={"external_subject": "new-user", "role": "member"},
    )
    assert response.status_code == 201
    assert captured["tenant_id"] == TENANT_ID
    assert captured["actor_subject_id"] == ACTOR_ID
    assert captured["target_subject_id"] == derive_subject_id(
        "https://securetoken.google.com/test-project", "new-user"
    )


def test_non_admin_cannot_manage_members(monkeypatch, client_for_role):
    monkeypatch.setattr(
        tenant_admin_api.membership_store,
        "list_members",
        lambda **_kwargs: [{"unexpected": True}],
    )
    assert client_for_role(role="member").get("/api/tenant/members").status_code == 403


def test_invitation_admin_uses_only_server_bound_tenant_and_uid(monkeypatch, client_for_role):
    commands = []

    def record(operation, **fields):
        commands.append((operation, fields))
        return {"invitation_id": str(TARGET_ID)}

    monkeypatch.setattr(tenant_admin_api.membership_store, "invitation", record)
    payload = {"external_subject": "new-member", "role": "member"}
    path = "/api/tenant/invitations"
    client = client_for_role()
    assert client_for_role(role="member").post(path, json=payload).status_code == 403
    assert client.post(path, json={**payload, "tenant_id": str(TENANT_ID)}).status_code == 422
    assert client.post(path, json=payload).status_code == 201
    assert client.delete(f"{path}/{TARGET_ID}").status_code == 200
    scope = {"tenant_id": str(TENANT_ID), "actor_subject_id": str(ACTOR_ID)}
    target = derive_subject_id("https://securetoken.google.com/test-project", "new-member")
    assert commands == [
        ("issue", {**scope, "target_subject_id": str(target), "role": "member"}),
        ("cancel", {**scope, "invitation_id": str(TARGET_ID)}),
    ]


def test_revocation_requires_explicit_confirmation(monkeypatch, client_for_role):
    called = False

    def revoke(**_kwargs):
        nonlocal called
        called = True
        return {"status": "revoked"}

    monkeypatch.setattr(tenant_admin_api.membership_store, "revoke_member", revoke)
    client = client_for_role()
    assert client.delete(f"/api/tenant/members/{TARGET_ID}").status_code == 409
    assert called is False
    response = client.delete(
        f"/api/tenant/members/{TARGET_ID}", params={"confirm": "true"}
    )
    assert response.status_code == 200
    assert response.json()["status"] == "revoked"


def test_policy_conflict_is_safe(monkeypatch, client_for_role):
    def conflict(**_kwargs):
        raise tenant_admin_api.MembershipConflictError("sensitive database detail")

    monkeypatch.setattr(tenant_admin_api.membership_store, "update_role", conflict)
    response = client_for_role().patch(
        f"/api/tenant/members/{TARGET_ID}", json={"role": "admin"}
    )
    assert response.status_code == 409
    assert "sensitive" not in response.text


def test_list_invitations_calls_membership_store(monkeypatch, client_for_role):
    captured = {}

    def invitation(operation, **kwargs):
        captured["operation"] = operation
        captured.update(kwargs)
        return {"invitations": [{"invitation_id": str(TARGET_ID), "role": "viewer"}]}

    monkeypatch.setattr(tenant_admin_api.membership_store, "invitation", invitation)
    response = client_for_role(role="owner").get("/api/tenant/invitations")
    assert response.status_code == 200
    assert captured == {
        "operation": "list",
        "actor_subject_id": str(ACTOR_ID),
        "tenant_id": str(TENANT_ID),
    }
    assert response.json()["invitations"][0]["role"] == "viewer"
    assert client_for_role(role="admin").get("/api/tenant/invitations").status_code == 200
    assert client_for_role(role="member").get("/api/tenant/invitations").status_code == 403
    assert client_for_role(role="viewer").get("/api/tenant/invitations").status_code == 403

    def conflict(*_args, **_kwargs):
        raise tenant_admin_api.MembershipConflictError("conflict")

    monkeypatch.setattr(tenant_admin_api.membership_store, "invitation", conflict)
    assert client_for_role(role="owner").get("/api/tenant/invitations").status_code == 409

    def unavailable(*_args, **_kwargs):
        raise tenant_admin_api.MembershipUnavailableError("down")

    monkeypatch.setattr(tenant_admin_api.membership_store, "invitation", unavailable)
    outage = client_for_role(role="owner").get("/api/tenant/invitations")
    assert outage.status_code == 503
    assert outage.headers.get("retry-after") == "5"

    monkeypatch.setattr(
        tenant_admin_api,
        "settings",
        replace(tenant_admin_api.settings, auth_mode="disabled"),
    )
    assert client_for_role(role="owner").get("/api/tenant/invitations").status_code == 403
