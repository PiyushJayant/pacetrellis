from __future__ import annotations

import json
import uuid

import pytest

from pacetrellis import membership, privacy, toolbox_store
from pacetrellis.toolbox_store import decode_rows

TENANT_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")
SUBJECT_ID = uuid.UUID("22222222-2222-4222-8222-222222222222")


def test_decode_rows_accepts_toolbox_result_shapes():
    assert decode_rows(json.dumps([{"role": "member"}])) == [
        {"role": "member"}
    ]
    assert decode_rows(json.dumps({"rows": [{"role": "viewer"}]})) == [
        {"role": "viewer"}
    ]


@pytest.mark.parametrize("invalid", ["42", '"row"', "[null]", '{"result":[true]}'])
def test_both_private_stores_reject_malformed_rows(monkeypatch, invalid):
    for store, error in (
        (membership.ToolboxMembershipStore(), membership.MembershipUnavailableError),
        (privacy.ToolboxPrivacyStore(), privacy.PrivacyUnavailableError),
    ):
        monkeypatch.setattr(store, "_tool", lambda name: lambda: invalid)
        with pytest.raises(error):
            store._invoke("read")


def test_private_stores_cache_and_close_independently(monkeypatch):
    clients = []

    class Client:
        def __init__(self, url, client_headers):
            clients.append(self)
            self.closed = False

        def load_tool(self, name):
            return object()

        def close(self):
            self.closed = True

    monkeypatch.setattr(toolbox_store, "ToolboxSyncClient", Client)
    members = membership.ToolboxMembershipStore()
    requests = privacy.ToolboxPrivacyStore()
    first = members._tool("read")
    assert first is members._tool("read")
    assert first is not requests._tool("read")
    members.close()
    assert clients[0].closed and not clients[1].closed
    assert first is not members._tool("read")
    members.close()
    requests.close()
    assert all(client.closed for client in clients)


def test_authorize_requires_one_active_valid_role(monkeypatch):
    store = membership.ToolboxMembershipStore()
    grant = {"role": "admin", "claim_id": None, "valid_since": 0}
    monkeypatch.setattr(store, "_invoke", lambda *_args, **_kwargs: [grant])
    assert store.authorize(
        tenant_id=TENANT_ID,
        subject_id=SUBJECT_ID,
        issuer="issuer",
        external_subject="external",
        claimed_role="admin", claim_id=None, authenticated_at=100,
    ) == "admin"
    monkeypatch.setattr(store, "_invoke", lambda *_args, **_kwargs: [])
    with pytest.raises(membership.MembershipDeniedError):
        store.authorize(
            tenant_id=TENANT_ID,
            subject_id=SUBJECT_ID,
            issuer="issuer",
            external_subject="external",
            claimed_role="admin", claim_id=None, authenticated_at=100,
        )


def test_membership_role_input_is_allowlisted():
    store = membership.ToolboxMembershipStore()
    with pytest.raises(ValueError, match="unsupported"):
        store.update_role(
            tenant_id=TENANT_ID,
            actor_subject_id=SUBJECT_ID,
            target_subject_id=SUBJECT_ID,
            role="superuser",
        )


def test_agent_toolsets_exclude_identity_administration():
    source = __import__("pathlib").Path("mcp_toolbox/tools.yaml").read_text()
    agent_section, private_section = source.split("  identity-admin-tools:", 1)
    assert "authorize_session" in source
    assert "provision_tenant_member" in private_section
    assert "invitation_command" in private_section
    for toolset in ("task-tools", "notes-tools", "calendar-tools"):
        start = agent_section.index(f"  {toolset}:")
        block = agent_section[start:]
        assert "authorize_session" not in block
        assert "provision_tenant_member" not in block
        assert "invitation_command" not in block


def test_invitation_subject_ids_are_mapped_only_for_sql(monkeypatch):
    store = membership.ToolboxMembershipStore()
    commands = []

    def command(name, *, operation, payload, policy_operation):
        assert name == "invitation_command" and policy_operation is True
        commands.append((operation, json.loads(payload)))
        return [{"result": "{}"}]

    monkeypatch.setattr(store, "_invoke", command)
    actor, target, tenant = str(uuid.uuid4()), str(SUBJECT_ID), str(TENANT_ID)
    store.invitation(
        "issue", actor_subject_id=actor, target_subject_id=target, tenant_id=tenant, role="member"
    )
    invite = str(uuid.uuid4())
    store.invitation("prepare", target_subject_id=target, invitation_id=invite)
    store.invitation("accept", target_subject_id=target, invitation_id=invite, authenticated_at="7")
    store.invitation("cancel", actor_subject_id=actor, tenant_id=tenant, invitation_id=invite)
    store.invitation("list", actor_subject_id=actor, tenant_id=tenant)
    assert commands == [
        ("issue", {"tenant_id": tenant, "role": "member", "actor": actor, "target": target}),
        ("prepare", {"target": target, "invitation_id": invite}),
        ("accept", {"target": target, "invitation_id": invite, "authenticated_at": "7"}),
        ("cancel", {"tenant_id": tenant, "actor": actor, "invitation_id": invite}),
        ("list", {"tenant_id": tenant, "actor": actor}),
    ]
    with pytest.raises(TypeError):
        store.invitation("issue", actor=target)


def test_authorize_session_requires_role_claim_and_revocation_bound(monkeypatch):
    store = membership.ToolboxMembershipStore()
    binding = uuid.uuid4()
    grant = {"role": "member", "claim_id": str(binding), "valid_since": 200}

    def invoke(name, **params):
        assert name == "authorize_session"
        assert params == {
            "tenant_id": str(TENANT_ID), "subject_id": str(SUBJECT_ID),
            "issuer": "issuer", "external_subject": "external",
        }
        return [grant]

    monkeypatch.setattr(store, "_invoke", invoke)
    args = dict(tenant_id=TENANT_ID, subject_id=SUBJECT_ID,
                issuer="issuer", external_subject="external")
    assert store.session_grant(**args) == membership.SessionGrant("member", binding, 200)
    for key in ("claim_id", "valid_since"):
        value = grant.pop(key)
        with pytest.raises(membership.MembershipUnavailableError):
            store.session_grant(**args)
        grant[key] = value
