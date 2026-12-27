"""Exercise real HTTP middleware with a synthetic identity provider."""

import json
import uuid
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pacetrellis import auth_session_api, identity, identity_provider
from pacetrellis.identity_provider import BINDING, Tokens, provider
from pacetrellis.membership import MembershipUnavailableError, membership_store

TENANT = "11111111-1111-4111-8111-111111111111"
INVITE = str(uuid.uuid4())
LOGIN = {"email": "member@example.invalid", "password": "test-password"}


@pytest.fixture
def auth(monkeypatch):
    configured = replace(
        identity.settings, auth_mode="identity_platform", identity_platform_web_api_key="test-key",
    )
    for module in (identity, identity_provider, auth_session_api):
        monkeypatch.setattr(module, "settings", configured)
    claims = {"app_tenant_id": TENANT, "app_role": "member"}
    state = {
        "claims": claims, "signed": claims.copy(), "auth_time": 100, "disabled": False,
        "role": "member", "claim_id": None, "valid_since": 0, "account_epoch": 0,
    }

    def token(*args, **kwargs):
        return {
            "iss": f"https://securetoken.google.com/{configured.identity_platform_project_id}",
            "sub": "account", "auth_time": state["auth_time"], **state["signed"],
        }

    def admin(action, **payload):
        assert action == "lookup"
        return {"users": [{
            "localId": "account", "customAttributes": json.dumps(state["claims"]),
            "validSince": str(state["account_epoch"]), "disabled": state["disabled"],
        }]}

    def invoke(name, **kwargs):
        assert name == "authorize_session"
        if state.get("revoked"):
            return []
        return [{key: state[key] for key in ("role", "claim_id", "valid_since")}]

    def sign_in(*_):
        state["signed"] = state["claims"].copy()
        return Tokens("session", "rotate", 3600)

    monkeypatch.setattr(identity.id_token, "verify_firebase_token", token)
    monkeypatch.setattr(provider, "_admin", admin)
    monkeypatch.setattr(provider, "sign_in", sign_in)
    monkeypatch.setattr(provider, "refresh", sign_in)
    monkeypatch.setattr(provider, "set_claims", lambda uid, data: state.update(claims=data))
    monkeypatch.setattr(membership_store, "_invoke", invoke)
    app = FastAPI()
    app.middleware("http")(identity.identity_middleware)
    app.include_router(auth_session_api.router)

    @app.post("/decision")
    def decide():
        return {"role": identity.require_identity().role}

    return TestClient(app), state


def test_sign_in_refresh_and_live_member_checks(auth):
    client, state = auth
    login = client.post("/auth/sign-in", json=LOGIN)
    assert login.headers["Cache-Control"] == "no-store"
    assert login.json()["tenant_id"] == TENANT and login.json()["id_token"] == "session"
    refresh = {"refresh_token": login.json()["refresh_token"]}
    assert client.post("/auth/refresh", json=refresh).json() == login.json()
    state["revoked"] = True
    assert client.post("/auth/refresh", json=refresh).status_code == 403
    assert client.post("/decision", headers={"Authorization": "Bearer session"}).status_code == 403


@pytest.mark.parametrize(("field", "value", "expected"), [
    ("disabled", True, 401), ("account_epoch", 101, 401), ("valid_since", 101, 403),
    ("auth_time", False, 401), ("role", "owner", 403), ("claim_id", INVITE, 403),
    ("claims", {"app_tenant_id": str(uuid.uuid4()), "app_role": "member"}, 401),
])
def test_old_bearer_does_not_reach_decision(auth, field, value, expected):
    client, state = auth
    state[field] = value
    headers = {"Authorization": "Bearer session"}
    assert client.post("/decision", headers=headers).status_code == expected


def test_fresh_sign_in_resynchronizes_changed_role_and_binding(auth):
    client, state = auth
    state.update(role="viewer", claim_id=INVITE, valid_since=99)
    assert client.post("/auth/refresh", json={"refresh_token": "rotate"}).status_code == 403
    response = client.post("/auth/sign-in", json=LOGIN)
    assert response.json()["role"] == "viewer"
    assert state["signed"] == {
        BINDING: INVITE, "app_role": "viewer", "app_tenant_id": TENANT,
    }


def test_claim_write_without_verified_refresh_never_activates(auth, monkeypatch):
    client, state = auth
    state.update(revoked=True, claims={"other": "preserve"})
    ops = []

    def invitation(operation, **fields):
        assert fields["invitation_id"] == INVITE
        ops.append(operation)
        if operation == "prepare":
            return {"tenant_id": TENANT, "role": "member"}
        assert state["signed"][BINDING] == INVITE and fields["role"] == "member"
        state.update(revoked=False, claim_id=INVITE)
        return {"status": "active"}

    monkeypatch.setattr(membership_store, "invitation", invitation)
    normal = provider.refresh

    def interrupted(token):
        raise MembershipUnavailableError("sensitive")

    monkeypatch.setattr(provider, "refresh", interrupted)
    accept = {**LOGIN, "invitation_id": INVITE}
    failure = client.post("/auth/sign-in", json=accept)
    assert failure.status_code == 503 and "sensitive" not in failure.text
    assert state["claims"]["other"] == "preserve" and ops == ["prepare"]
    assert client.post("/auth/sign-in", json=LOGIN).status_code == 403
    monkeypatch.setattr(provider, "refresh", normal)
    assert client.post("/auth/sign-in", json=accept).status_code == 200
    assert ops == ["prepare", "prepare", "accept"]


@pytest.mark.parametrize("payload", [
    {**LOGIN, "tenant_id": TENANT}, {**LOGIN, "invitation_id": "x"}, {"password": [LOGIN]},
])
def test_invalid_credentials_cannot_echo_request(auth, payload):
    client, _ = auth
    response = client.post("/auth/sign-in", json=payload)
    assert response.status_code == 422
    assert LOGIN["password"] not in response.text and LOGIN["email"] not in response.text
    assert response.headers["cache-control"] == "no-store"


def test_deployment_secret_reference_never_passes_key_in_plaintext():
    deploy = Path("setup/deploy.sh").read_text().split("deploy_assistant() {")[1]
    app = deploy.split("setup_analytics() {")[0]
    assert 'secret_version "${IDENTITY_PLATFORM_WEB_API_KEY_SECRET}"' in app
    assert '[[ "${web_key_version}" =~ ^[0-9]+$ ]]' in app
    assert "${web_key_secret}" in next(s for s in app.splitlines() if "--set-secrets" in s)
    assert "WEB_API_KEY" not in next(s for s in app.splitlines() if "--set-env-vars" in s)


def test_transport_binds_realm_and_avoids_credentials_in_urls(monkeypatch):
    configured = replace(
        identity.settings, auth_mode="identity_platform", identity_platform_tenant_id="realm",
        identity_platform_web_api_key="example-web-key",
    )
    monkeypatch.setattr(identity_provider, "settings", configured)
    post = MagicMock()
    post.return_value.status_code = 200
    post.return_value.json.side_effect = [
        {"idToken": "one", "refreshToken": "rotate", "expiresIn": "3600"},
        {"id_token": "two", "refresh_token": "next", "expires_in": "3599"},
    ]
    monkeypatch.setattr(identity_provider.requests, "post", post)
    tokens = provider.sign_in(**LOGIN)
    refreshed = provider.refresh(tokens.refresh_token)
    assert refreshed == Tokens("two", "next", 3599)
    first, second = post.call_args_list
    assert first.kwargs["json"] == {**LOGIN, "tenantId": "realm", "returnSecureToken": True}
    assert second.kwargs["data"] == {"grant_type": "refresh_token", "refresh_token": "rotate"}
    for call in (first, second):
        assert "?" not in call.args[0] and call.kwargs["allow_redirects"] is False
        assert call.kwargs["headers"] == {"X-Goog-Api-Key": "example-web-key"}
    monkeypatch.setattr(identity_provider.google.auth, "default", lambda **kwargs: ("adc", None))
    session = MagicMock()
    session.post.return_value.status_code = 200
    session.post.return_value.json.return_value = {}
    monkeypatch.setattr(identity_provider, "AuthorizedSession", lambda _: session)
    monkeypatch.setattr(provider, "_session", None)
    session.__enter__.return_value = session
    provider.set_claims("account", {"app_role": "member"})
    assert session.post.call_args.args[0].endswith("/tenants/realm/accounts:update")
    assert session.post.call_args.kwargs["json"]["localId"] == "account"
    post.return_value.status_code = 400
    with pytest.raises(ValueError):
        provider.sign_in(**LOGIN)
    post.return_value.status_code = 502
    with pytest.raises(MembershipUnavailableError):
        provider.refresh("rotate")


@pytest.mark.parametrize("metadata", [
    {}, {"validSince": -1}, {"validSince": False}, {"validSince": 100.5},
    {"validSince": " 100"}, {"validSince": None},
])
def test_untrusted_revocation_metadata_denies_access(monkeypatch, metadata):
    monkeypatch.setattr(provider, "_admin", lambda *args, **kw: {
        "users": [{"localId": "account", **metadata}],
    })
    with pytest.raises(ValueError):
        provider.account("account", 100)


@pytest.mark.parametrize("mode,app,key", [
    ("disabled", "full", "key"), ("identity_platform", "analytics_only", "key"),
    ("identity_platform", "full", ""),
])
def test_claim_updates_require_password_exchange_mode(monkeypatch, mode, app, key):
    monkeypatch.setattr(identity_provider, "settings", replace(
        identity.settings, auth_mode=mode, app_mode=app, identity_platform_web_api_key=key,
    ))
    monkeypatch.setattr(provider, "_admin", lambda *a, **kw: pytest.fail("unexpected update"))
    with pytest.raises(MembershipUnavailableError, match="claim updates"):
        provider.set_claims("account", {"app_role": "owner"})


def test_disabled_route_and_cross_site_posts_never_exchange_credentials(auth, monkeypatch):
    client, _ = auth
    monkeypatch.setattr(provider, "sign_in", lambda *_: pytest.fail("unexpected exchange"))
    assert client.post(
        "/auth/sign-in", json=LOGIN, headers={"Sec-Fetch-Site": "cross-site"}
    ).status_code == 400
    assert client.post("/auth/sign-in", json={**LOGIN, "extra": "x"*16384}).status_code == 413
    monkeypatch.setattr(
        auth_session_api, "settings",
        replace(auth_session_api.settings, identity_platform_web_api_key=""),
    )
    assert client.post("/auth/sign-in", json=LOGIN).status_code == 503


@pytest.mark.parametrize(("token_realm", "account_realm", "expected"), [
    ("", "realm-a", 401),
    ("realm-b", "realm-a", 401),
    ("realm-a", "realm-b", 401),
    ("realm-a", "", 401),
    ("realm-a", "realm-a", 200),
])
def test_realm_mismatch_is_rejected_at_token_and_account_checks(
    auth, monkeypatch, token_realm, account_realm, expected,
):
    client, state = auth
    configured = replace(
        identity.settings,
        auth_mode="identity_platform",
        identity_platform_tenant_id="realm-a",
        identity_platform_web_api_key="test-key",
    )
    for module in (identity, identity_provider, auth_session_api):
        monkeypatch.setattr(module, "settings", configured)

    def token(*args, **kwargs):
        firebase = {"tenant": token_realm} if token_realm else {}
        return {
            "iss": f"https://securetoken.google.com/{configured.identity_platform_project_id}",
            "sub": "account", "auth_time": state["auth_time"],
            "firebase": firebase, **state["signed"],
        }

    def admin(action, **payload):
        assert action == "lookup"
        user = {
            "localId": "account", "customAttributes": json.dumps(state["claims"]),
            "validSince": "0", "disabled": False,
        }
        if account_realm:
            user["tenantId"] = account_realm
        return {"users": [user]}

    monkeypatch.setattr(identity.id_token, "verify_firebase_token", token)
    monkeypatch.setattr(provider, "_admin", admin)
    response = client.post("/decision", headers={"Authorization": "Bearer session"})
    assert response.status_code == expected


def test_orphan_claims_confer_no_access_and_block_cross_tenant_invite(auth, monkeypatch):
    client, state = auth
    other_tenant = str(uuid.uuid4())
    state.update(revoked=True, claims={"app_tenant_id": other_tenant, "app_role": "member"})
    state["signed"] = state["claims"].copy()
    assert client.post("/decision", headers={"Authorization": "Bearer session"}).status_code == 403
    ops = []

    def invitation(operation, **fields):
        ops.append(operation)
        assert operation == "prepare"
        return {"tenant_id": TENANT, "role": "member"}

    monkeypatch.setattr(membership_store, "invitation", invitation)
    response = client.post("/auth/sign-in", json={**LOGIN, "invitation_id": INVITE})
    assert response.status_code == 409
    assert ops == ["prepare"]
    assert state["claims"]["app_tenant_id"] == other_tenant


@pytest.mark.parametrize("failure_mode", ["lookup_503", "adc_error"])
def test_provider_outage_denies_protected_routes_and_refresh(monkeypatch, auth, failure_mode):
    client, _ = auth
    monkeypatch.setattr(provider, "_session", None)
    if failure_mode == "lookup_503":
        resp = MagicMock(status_code=503)
        session = MagicMock()
        session.__enter__.return_value = session
        session.post.return_value = resp
        monkeypatch.setattr(identity_provider.google.auth, "default", lambda **kw: ("adc", None))
        monkeypatch.setattr(identity_provider, "AuthorizedSession", lambda _: session)
        admin_fn = identity_provider.IdentityPlatform._admin.__get__(provider)
        monkeypatch.setattr(provider, "_admin", admin_fn)
    else:
        def boom(**kwargs):
            raise identity.GoogleAuthError("provider offline")

        monkeypatch.setattr(identity_provider.google.auth, "default", boom)
        admin_fn = identity_provider.IdentityPlatform._admin.__get__(provider)
        monkeypatch.setattr(provider, "_admin", admin_fn)
    assert client.post("/decision", headers={"Authorization": "Bearer session"}).status_code == 503
    assert client.post("/auth/refresh", json={"refresh_token": "rotate"}).status_code == 503


@pytest.mark.parametrize(("db_role", "expected"), [
    ("viewer", 403), ("member", 403), ("admin", 200), ("owner", 200),
])
def test_tenant_admin_route_uses_database_role_not_claimed_owner(
    monkeypatch, db_role, expected,
):
    from pacetrellis import tenant_admin_api

    configured = replace(identity.settings, auth_mode="identity_platform")
    for module in (identity, tenant_admin_api):
        monkeypatch.setattr(module, "settings", configured)
    claimed = identity.RequestIdentity(
        uuid.UUID(TENANT), uuid.uuid4(), "account", "issuer", "owner", claimed_role="owner",
    )
    monkeypatch.setattr(identity._verifier, "verify", lambda _: claimed)
    monkeypatch.setattr(membership_store, "authorize", lambda **_: db_role)
    monkeypatch.setattr(membership_store, "list_members", lambda *_a, **_kw: [])
    app = FastAPI()
    app.middleware("http")(identity.identity_middleware)
    app.include_router(tenant_admin_api.router)
    response = TestClient(app).get(
        "/api/tenant/members", headers={"Authorization": "Bearer valid"}
    )
    assert response.status_code == expected
