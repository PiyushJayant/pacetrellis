import asyncio
import json
from uuid import uuid4

import pytest
from google.adk.cli.service_registry import get_service_registry

from productivity_intelligence import runtime_store
from productivity_intelligence.artifact_store import TenantArtifactService
from productivity_intelligence.chat_session_store import TenantSessionService
from productivity_intelligence.identity import RequestIdentity, identity_scope
from productivity_intelligence.memory_store import ScopedMemoryService


def test_registry_selects_all_private_services():
    uri = runtime_store.register_services()
    registry = get_service_registry()
    assert isinstance(registry.create_session_service(uri), TenantSessionService)
    assert isinstance(registry.create_artifact_service(uri), TenantArtifactService)
    assert isinstance(registry.create_memory_service(uri), ScopedMemoryService)


def test_scope_is_rebound_in_thread_and_errors_are_sanitized(monkeypatch):
    calls = []

    def invoke(**params):
        calls.append(params)
        if len(calls) == 3:
            raise ValueError("private data")
        answer = {} if len(calls) == 1 else {"error": "forbidden"}
        return json.dumps([{"result": json.dumps(answer)}])

    monkeypatch.setattr(runtime_store, "_tools", {"runtime_command": invoke})
    for i in range(3):
        actor = RequestIdentity(uuid4(), uuid4(), "uid", "issuer", "member")
        with identity_scope(actor):
            command = runtime_store.execute("session_list", {})
            if not i:
                assert asyncio.run(command) == {}
            else:
                with pytest.raises(PermissionError if i == 1 else RuntimeError) as failure:
                    asyncio.run(command)
                assert "private data" not in str(failure.value)
        assert calls[-1]["subject_id"] == str(actor.subject_id)
        assert calls[-1]["tenant_id"] == str(actor.tenant_id)
    with pytest.raises(RuntimeError):
        asyncio.run(runtime_store.execute("session_list", {}))
    assert len(calls) == 3
