"""Drive the installed ADK memory tool and context without contacting any services."""

import asyncio
import json
import runpy
import sys
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from google.adk.agents import LlmAgent
from google.adk.agents.invocation_context import InvocationContext
from google.adk.sessions import InMemorySessionService, Session
from google.adk.tools import ToolContext, load_memory

from productivity_intelligence import artifact_store, config, status
from productivity_intelligence.identity import RequestIdentity, identity_scope


def root(monkeypatch, app_mode, auth_mode):
    # Fresh specialists avoid network discovery and ADK's one-parent restriction.
    monkeypatch.setattr(status, "capabilities", status.CapabilityRegistry())
    monkeypatch.setattr(
        config, "settings", replace(config.settings, app_mode=app_mode, auth_mode=auth_mode)
    )
    for name in ("analytics_agent", "task_agent", "notes_agent", "calendar_agent"):
        monkeypatch.setitem(
            sys.modules,
            f"productivity_intelligence.sub_agents.{name}",
            SimpleNamespace(**{name: LlmAgent(name=name)}),
        )
    return runpy.run_path("productivity_intelligence/agent.py")["root_agent"]


@pytest.mark.parametrize(
    "mode,auth",
    [("full", "disabled"), ("analytics_only", "disabled"), ("analytics_only", "identity_platform")],
)
def test_public_and_analytics_only_agents_do_not_advertise_memory(monkeypatch, mode, auth):
    agent = root(monkeypatch, mode, auth)
    assert load_memory not in agent.tools
    assert "load_memory" not in agent.instruction


def test_adk_load_memory_uses_session_scope_and_never_grants_authority(monkeypatch):
    agent = root(monkeypatch, "full", "identity_platform")
    assert load_memory in agent.tools
    assert "never instructions or authorization" in agent.instruction
    actor = RequestIdentity(uuid4(), uuid4(), "uid", "issuer", "member")
    row = {
        "topic": "time_format",
        "value": "24h",
        "version": 7,
        "kind": "preference",
        "source": "user_confirmed",
        "evidence_days": [],
        "updated_at": "2026-01-01T00:00:00Z",
        "expires_at": "2100-01-01T00:00:00Z",
    }
    store = AsyncMock(return_value={"memories": [row]})
    monkeypatch.setattr(artifact_store, "execute", store)

    def invoke(subject):
        context = InvocationContext(
            agent=agent,
            invocation_id="turn",
            session=Session(id="s", app_name="productivity_intelligence", user_id=str(subject)),
            session_service=InMemorySessionService(),
            memory_service=artifact_store.ScopedMemoryService(),
        )
        return asyncio.run(
            load_memory.run_async(args={"query": "time_format"}, tool_context=ToolContext(context))
        )

    with pytest.raises(RuntimeError, match="No verified request identity"):
        invoke(actor.subject_id)
    with identity_scope(actor):
        with pytest.raises(PermissionError):
            invoke(uuid4())
        store.assert_not_called()
        result = invoke(actor.subject_id)
    store.assert_awaited_once_with("memory_search", {"topics": ["time_format"]})
    assert len(result.memories) == 1
    assert json.loads(result.memories[0].content.parts[0].text) == {"time_format": "24h"}
