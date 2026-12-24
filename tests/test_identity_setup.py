"""Exercise Identity Platform bootstrap using an in-memory HTTP transport."""

from __future__ import annotations

import json
import sys
from unittest.mock import MagicMock

import pytest
import requests

from setup import identity_setup

API = "https://identitytoolkit.googleapis.com"
PROJECT = "projects/example-project"
UID = "synthetic-account"
TENANT = "11111111-1111-4111-8111-111111111111"
OWNER = {"app_tenant_id": TENANT, "app_role": "owner"}
HOOK = "https://example.invalid/before-create"


def response(data, status=200):
    result = requests.Response()
    result.status_code = status
    result._content = json.dumps(data).encode()
    return result


@pytest.fixture
def provider(approved_operation, monkeypatch):
    for name, value in {
        "IDENTITY_PLATFORM_PROJECT_ID": "example-project",
        "IDENTITY_PLATFORM_TENANT_ID": "",
        "BOOTSTRAP_IDP_SUBJECT": UID,
        "IDENTITY_TENANT_CLAIM": "app_tenant_id",
        "IDENTITY_ROLE_CLAIM": "app_role",
        "DEFAULT_TENANT_ID": TENANT,
        "IDENTITY_PASSWORD_MIN_LENGTH": "12",
        "IDENTITY_PASSWORD_MAX_LENGTH": "128",
        "ENABLE_IDENTITY_CONTROLLED_REGISTRATION": "true",
        "IDENTITY_BEFORE_CREATE_URL": HOOK,
        "CLOUD_OPERATION_ACTIVE": "true", "ENABLE_BILLABLE_OPERATIONS": "true",
        "BILLING_ACK": "I_ACKNOWLEDGE_GCP_CHARGES",
        "CLOUD_APPROVED_PROJECT": "example-project", "CLOUD_APPROVED_ACTION": "identity",
        "GOOGLE_CLOUD_PROJECT": "example-project",
    }.items():
        monkeypatch.setenv(name, value)
    session = MagicMock()
    session.__enter__.return_value = session
    session.adc.return_value = ("synthetic", None)
    monkeypatch.setattr(identity_setup.google.auth, "default", session.adc)
    monkeypatch.setattr(identity_setup, "AuthorizedSession", lambda _: session)
    session.get.return_value = response({"blockingFunctions": {"triggers": {
        "beforeSignIn": {"functionUri": "https://example.invalid/retain"},
        "beforeCreate": {"functionUri": HOOK},
    }}})
    session.patch.return_value = response({"name": PROJECT + "/config"})
    return session


@pytest.mark.parametrize("value", ["True", "FALSE", " true ", "", "yes"])
def test_registration_requires_canonical_boolean(provider, monkeypatch, value):
    monkeypatch.setenv("ENABLE_IDENTITY_CONTROLLED_REGISTRATION", value)
    with pytest.raises(ValueError, match="ENABLE_IDENTITY_CONTROLLED_REGISTRATION"):
        identity_setup.configure(apply=False)
    provider.adc.assert_not_called()


def lookup(attributes, realm=""):
    account = {"localId": UID, "customAttributes": json.dumps(attributes)}
    if realm:
        account["tenantId"] = realm
    return response({"users": [account]})


@pytest.mark.parametrize(("setting", "original"), [
    ("IDENTITY_TENANT_CLAIM", "app_tenant_id"), ("IDENTITY_ROLE_CLAIM", "app_role"),
])
@pytest.mark.parametrize("prefix", ["custom", 'quoted"\\\u2603'])
@pytest.mark.parametrize("size", [1000, 1001])
def test_owner_claim_size_before_lookup(provider, monkeypatch, setting, original, prefix, size):
    owner = OWNER.copy()
    value = owner.pop(original)
    base = json.dumps({**owner, prefix: value}, separators=(",", ":"))
    key = prefix + "x" * (size - len(base))
    owner[key] = value
    monkeypatch.setenv(setting, key)
    if size > 1000:
        for apply in (False, True):
            with pytest.raises(ValueError, match="attributes exceed provider limit") as error:
                identity_setup.configure(apply=apply)
            assert key not in str(error.value)
        provider.adc.assert_not_called()
        provider.post.assert_not_called()
        provider.patch.assert_not_called()
        return
    identity_setup.configure(apply=False)
    provider.adc.assert_not_called()
    provider.post.side_effect = [lookup({}), response({"localId": UID}), lookup(owner)]
    identity_setup.configure(apply=True)
    sent = provider.post.call_args_list[1].kwargs["json"]["customAttributes"]
    assert len(sent) == size
    assert json.loads(sent) == owner


@pytest.mark.parametrize("size", [1000, 1001])
def test_merged_claim_size_before_writes(provider, size):
    base = json.dumps({**OWNER, "other": ""}, separators=(",", ":"))
    existing = {"other": "x" * (size - len(base))}
    merged = {**existing, **OWNER}
    provider.post.side_effect = [lookup(existing), response({"localId": UID}), lookup(merged)]
    if size > 1000:
        with pytest.raises(ValueError, match="attributes exceed provider limit"):
            identity_setup.configure(apply=True)
        provider.post.assert_called_once()
        provider.get.assert_not_called()
        provider.patch.assert_not_called()
        return
    identity_setup.configure(apply=True)
    sent = provider.post.call_args_list[1].kwargs["json"]["customAttributes"]
    assert len(sent) == size
    assert json.loads(sent) == merged


@pytest.mark.parametrize("realm", ["", "realm-1"])
def test_bootstrap_targets_exact_account_and_preserves_attributes(provider, monkeypatch, realm):
    monkeypatch.setenv("IDENTITY_PLATFORM_TENANT_ID", realm)
    path = PROJECT + ("/tenants/" + realm if realm else "")
    config = path if realm else PROJECT + "/config"
    provider.patch.return_value = response({"name": config})
    existing = {"unrelated": {"features": [True, 3]}}
    expected = {**existing, **OWNER}
    provider.post.side_effect = [
        lookup(existing, realm), response({"localId": UID}), lookup(expected, realm)
    ]
    result = identity_setup.configure(apply=True)
    assert result["validated"] and result["realm"] == realm
    assert not result["registration_enforcement_verified"]
    assert not result["public_signup_disabled"]
    assert "unrelated" not in str(result)
    first, update, verify = provider.post.call_args_list
    assert first == verify
    assert first.args == (f"{API}/v1/{path}/accounts:lookup",)
    assert first.kwargs["json"] == {"localId": [UID]}
    assert update.args == (f"{API}/v1/{path}/accounts:update",)
    assert update.kwargs["json"]["localId"] == UID
    assert json.loads(update.kwargs["json"]["customAttributes"]) == expected
    assert provider.get.call_args.args == (f"{API}/v2/{PROJECT}/config",)
    patch = provider.patch.call_args
    assert patch.args == (f"{API}/v2/{config}",)
    body = patch.kwargs["json"]
    mask = set(patch.kwargs["params"]["updateMask"].split(","))
    policy = body["passwordPolicyConfig"]
    assert policy["passwordPolicyEnforcementState"] == "ENFORCE"
    assert policy["forceUpgradeOnSignin"] is True
    assert policy["passwordPolicyVersions"] == [{"customStrengthOptions": {
        "containsUppercaseCharacter": True, "containsLowercaseCharacter": True,
        "containsNumericCharacter": True, "containsNonAlphanumericCharacter": True,
        "minPasswordLength": 12, "maxPasswordLength": 128,
    }}]
    if realm:
        assert mask == {"passwordPolicyConfig", "allowPasswordSignup", "enableEmailLinkSignin"}
        assert body["allowPasswordSignup"] and not body["enableEmailLinkSignin"]
        assert "blockingFunctions" not in body and "signIn" not in body
    else:
        assert "blockingFunctions.triggers" in mask
        assert body["blockingFunctions"]["triggers"] == {
            "beforeSignIn": {"functionUri": "https://example.invalid/retain"},
            "beforeCreate": {"functionUri": HOOK},
        }
        assert body["signIn"]["email"] == {"enabled": True, "passwordRequired": True}
    for call in (first, update, verify, patch, provider.get.call_args):
        assert call.kwargs["allow_redirects"] is False and call.kwargs["timeout"] == 30
    provider.__exit__.assert_called_once()


@pytest.mark.parametrize("users", [
    None, [], [None], [{"localId": UID}, {"localId": UID}], [{"localId": "different"}],
    [{"localId": UID, "tenantId": "wrong"}], [{"localId": UID, "disabled": True}],
    [{"localId": UID, "disabled": "false"}], [{"localId": UID, "customAttributes": "["}],
    [{"localId": UID, "customAttributes": "[]"}], [{"localId": UID, "customAttributes": None}],
])
def test_invalid_account_blocks_all_writes(provider, users):
    provider.post.return_value = response({"users": users})
    with pytest.raises(RuntimeError):
        identity_setup.configure(apply=True)
    provider.post.assert_called_once()
    provider.patch.assert_not_called()


@pytest.mark.parametrize("claims", [
    {"app_tenant_id": "other"}, {"app_role": "member"}, {**OWNER, "app_membership_id": "v1"},
    {"app_role": None}, {"other": "x" * 1000},
])
def test_conflicting_or_oversized_attributes_block_policy_and_claim_updates(provider, claims):
    provider.post.return_value = lookup(claims)
    with pytest.raises((RuntimeError, ValueError)):
        identity_setup.configure(apply=True)
    provider.post.assert_called_once()
    provider.patch.assert_not_called()


def test_tenant_requires_matching_hook_and_never_falls_back_to_project(provider, monkeypatch):
    monkeypatch.setenv("IDENTITY_PLATFORM_TENANT_ID", "realm")
    provider.post.return_value = lookup({})
    with pytest.raises(RuntimeError, match="selected identity"):
        identity_setup.configure(apply=True)
    provider.post.return_value = lookup({}, "realm")
    provider.get.return_value = response({})
    with pytest.raises(RuntimeError, match="beforeCreate"):
        identity_setup.configure(apply=True)
    assert all("/tenants/realm/accounts:lookup" in c.args[0] for c in provider.post.call_args_list)
    provider.patch.assert_not_called()


def test_ambiguous_claim_update_can_be_retried_without_rewriting(provider, monkeypatch, capsys):
    monkeypatch.setenv("ENABLE_IDENTITY_CONTROLLED_REGISTRATION", "false")
    monkeypatch.setattr(sys, "argv", ["identity_setup.py", "--apply"])
    provider.post.side_effect = [
        lookup({}), requests.Timeout("sensitive transport error"), lookup(OWNER), lookup(OWNER)
    ]
    with pytest.raises(RuntimeError, match="unavailable") as failed:
        identity_setup.main()
    assert "sensitive" not in str(failed.value)
    identity_setup.main()
    output = capsys.readouterr().out
    assert "validated" in output and UID not in output and HOOK not in output
    assert sum(c.args[0].endswith(":update") for c in provider.post.call_args_list) == 1
    provider.get.assert_not_called()
    assert "blockingFunctions" not in provider.patch.call_args.kwargs["json"]


@pytest.mark.parametrize("failure", [
    [response({"localId": "wrong"})],
    [response({"localId": UID}), lookup({})],
    [response({"localId": UID}), lookup(OWNER, "wrong")],
    [response({}, 307)], [response({}, 503)],
])
def test_mismatched_or_failed_writes_are_never_reported_as_validated(provider, failure):
    provider.post.side_effect = [lookup({}), *failure]
    with pytest.raises(RuntimeError):
        identity_setup.configure(apply=True)


def test_plan_and_closed_gate_never_touch_credentials(provider, monkeypatch):
    monkeypatch.setenv("CLOUD_OPERATION_ACTIVE", "false")
    plan = identity_setup.configure(apply=False)
    assert plan["before_create_url_configured"] and not plan["public_signup_disabled"]
    with pytest.raises(RuntimeError, match="Cloud operation"):
        identity_setup.configure(apply=True)
    provider.adc.assert_not_called()


@pytest.mark.parametrize(("key", "value"), [
    ("BOOTSTRAP_IDP_SUBJECT", " padded"), ("BOOTSTRAP_IDP_SUBJECT", "x" * 129),
    ("IDENTITY_ROLE_CLAIM", "app_tenant_id"), ("IDENTITY_TENANT_CLAIM", "app_membership_id"),
    ("IDENTITY_ROLE_CLAIM", "sub"), ("IDENTITY_TENANT_CLAIM", "auth_time"),
    ("IDENTITY_PLATFORM_TENANT_ID", "../realm"), ("IDENTITY_PLATFORM_PROJECT_ID", "bad/path"),
    ("IDENTITY_BEFORE_CREATE_URL", ""), ("IDENTITY_BEFORE_CREATE_URL", "http://example.invalid"),
    ("IDENTITY_BEFORE_CREATE_URL", "https://invalid address"),
    ("IDENTITY_BEFORE_CREATE_URL", "https://example.invalid/bad path"),
    ("IDENTITY_BEFORE_CREATE_URL", "https://example.invalid/bad\tpath"),
    ("IDENTITY_BEFORE_CREATE_URL", "https://example.invalid:/hook"),
    ("IDENTITY_BEFORE_CREATE_URL", "https://example.invalid/hook#"),
    ("IDENTITY_TENANT_CLAIM", " app_tenant_id"),
    ("IDENTITY_BEFORE_CREATE_URL", "https://example.invalid:0"),
    ("IDENTITY_BEFORE_CREATE_URL", "https://example.invalid/#fragment"),
    ("DEFAULT_TENANT_ID", "invalid"),
])
def test_malformed_settings_rejected_before_provider_access(provider, monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    with pytest.raises(ValueError):
        identity_setup.configure(apply=True)
    provider.adc.assert_not_called()
