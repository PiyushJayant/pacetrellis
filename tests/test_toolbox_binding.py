"""Exercise the pinned Toolbox SDK with only the network transport replaced."""

import importlib
import inspect
import sys
import uuid
from dataclasses import replace
from pathlib import Path

import pytest
import yaml
from toolbox_core.client import McpHttpTransportV20250618
from toolbox_core.protocol import ManifestSchema

from productivity_intelligence import config as app_config
from productivity_intelligence import status, tools
from productivity_intelligence.config import settings
from productivity_intelligence.identity import RequestIdentity, identity_scope
from productivity_intelligence.tokenization import subject_token, tenant_token


@pytest.fixture
def toolbox(monkeypatch):
    config = yaml.safe_load(Path("mcp_toolbox/tools.yaml").read_text(encoding="utf-8"))
    calls = []

    async def discover(self, name, headers):
        return ManifestSchema(
            serverVersion="0.23.0",
            tools={
                key: {
                    field: config["tools"][key][field]
                    for field in ("description", "parameters")
                }
                for key in config["toolsets"][name]
            },
        )

    async def invoke(self, name, payload, headers):
        calls.append((name, dict(payload)))
        return "[]"

    monkeypatch.setattr(tools, "_toolbox_headers", None)
    monkeypatch.setattr(tools, "_toolbox_clients", [])
    monkeypatch.setattr(McpHttpTransportV20250618, "tools_list", discover)
    monkeypatch.setattr(McpHttpTransportV20250618, "tool_invoke", invoke)
    try:
        yield config, calls
    finally:
        tools.close_toolbox_clients()


def test_sensitive_tool_descriptions_distinguish_proposals_from_demo_writes(toolbox):
    from productivity_intelligence.guardrails import APPROVAL_TARGETS

    config, _ = toolbox
    for name in (*APPROVAL_TARGETS, "create_event"):
        description = config["tools"][name]["description"].lower()
        assert "authenticated" in description and "only proposes" in description
        assert "approvals" in description and "chat cannot grant approval" in description
        assert "demo mode" in description
        if name.startswith("delete"):
            assert "confirmation" in description and "explicit" in description


def test_full_startup_registers_all_specialists(toolbox, monkeypatch):
    # Force fresh specialist instances so a previous ADK parent or failed
    # discovery cannot make this startup test pass or fail by import order.
    registry = status.CapabilityRegistry()
    monkeypatch.setattr(status, "capabilities", registry)
    monkeypatch.setattr(app_config, "settings", replace(settings, app_mode="full"))
    for name in ("agent", "sub_agents.task_agent", "sub_agents.calendar_agent",
                 "sub_agents.notes_agent", "sub_agents.analytics_agent"):
        path = f"productivity_intelligence.{name}"
        parent, attr = path.rsplit(".", 1)
        monkeypatch.delattr(importlib.import_module(parent), attr, raising=False)
        monkeypatch.delitem(sys.modules, path, raising=False)
    root = importlib.import_module("productivity_intelligence.agent").root_agent
    assert {a.name for a in root.sub_agents} == {
        "task_agent", "notes_agent", "calendar_agent", "analytics_agent",
    }
    assert registry.snapshot()["ready"] is True
    assert len(tools._toolbox_clients) == 3


@pytest.mark.parametrize("group", ["task-tools", "notes-tools", "calendar-tools"])
def test_sdk_binds_only_server_arguments_at_call_time(group, toolbox):
    config, calls = toolbox
    loaded = tools.load_toolset(group)
    assert loaded is not None
    assert {t.__name__ for t in loaded} == set(config["toolsets"][group])
    assert len(tools._toolbox_clients) == 1
    for tool in loaded:
        name = tool.__name__
        hidden = {"subject_id", "tenant_id"}
        if name.startswith("create_"):
            hidden.update({"subject_token", "tenant_token"})
        params = config["tools"][name]["parameters"]
        args = {
            p["name"]: (1 if p["type"] == "integer" else "example")
            for p in params if p["name"] not in hidden
        }
        assert set(inspect.signature(tool).parameters) == args.keys()
        with pytest.raises(RuntimeError, match="No verified request identity"):
            tool(**args)
        for _ in range(2):
            tenant, subject = uuid.uuid4(), uuid.uuid4()
            identity = RequestIdentity(tenant, subject, "user", "issuer", "member")
            with identity_scope(identity):
                for key in hidden:
                    with pytest.raises(TypeError):
                        tool(**args, **{key: "override"})
                assert tool(**args) == "[]"
            expected = dict(args, tenant_id=str(tenant), subject_id=str(subject))
            if name.startswith("create_"):
                expected.update(
                    tenant_token=tenant_token(settings.pseudonymization_key, tenant),
                    subject_token=subject_token(settings.pseudonymization_key, tenant, subject),
                )
            assert calls.pop() == (name, expected)
            assert not calls
    tools.close_toolbox_clients()
    assert not tools._toolbox_clients


@pytest.mark.parametrize("change", ["missing_id", "missing_token", "extra", "admin", "missing"])
def test_sdk_rejects_toolset_drift_and_releases_client(toolbox, monkeypatch, change):
    config, calls = toolbox
    closed = []
    close = tools.ToolboxSyncClient.close

    def record_close(client):
        closed.append(client)
        close(client)

    monkeypatch.setattr(tools.ToolboxSyncClient, "close", record_close)
    if change == "missing_id":
        config["tools"]["list_notes"]["parameters"].pop()
    elif change == "missing_token":
        config["tools"]["create_note"]["parameters"].pop()
    elif change == "extra":
        config["tools"]["list_notes"]["parameters"].append(
            {"name": "subject_token", "type": "string", "description": "unexpected"}
        )
    elif change == "admin":
        config["toolsets"]["notes-tools"].append("authorize_session")
    else:
        config["toolsets"]["notes-tools"].pop()
    assert tools.load_toolset("notes-tools") is None
    assert len(closed) == 1
    assert not tools._toolbox_clients
    assert not calls
