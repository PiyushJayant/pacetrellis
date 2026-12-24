"""Private, request-scoped ADK storage over IAM-protected Toolbox."""

from __future__ import annotations

import atexit
import json
import logging
import threading
import time
from typing import Any

from google.adk.cli.service_registry import get_service_registry
from starlette.concurrency import run_in_threadpool
from toolbox_core import ToolboxSyncClient

from productivity_intelligence.config import settings
from productivity_intelligence.google_auth_headers import RefreshingGoogleAuthHeaders
from productivity_intelligence.identity import require_identity
from productivity_intelligence.runtime_tracing import runtime_span

_LOG = logging.getLogger(__name__)
_lock = threading.Lock()
_tools: dict[str, Any] = {}
_SERVICES = {
    "console": "console_command",
    "learning": "learning_command",
    "context": "context_command",
    "review": "review_command",
    "action": "action_command",
    "create": "create_command",
    "quota": "quota_command",
    "session": "runtime_command",
    "artifact": "runtime_command",
    "workflow": "workflow_command",
    "memory": "memory_command",
    "watch": "watch_command",
    "skill": "skill_command",
}


def authorize_scope(app_name: str, user_id: str) -> None:
    """Bind every ADK storage service to this application and signed-in subject."""
    if app_name != "productivity_intelligence" or user_id != str(require_identity().subject_id):
        raise PermissionError("The requested scope is not authorized.")


class StorageUnavailable(RuntimeError):
    """Safe to surface through ADK exception handlers."""


def _tool(name: str):
    with _lock:
        if name not in _tools:
            auth = RefreshingGoogleAuthHeaders(audience=settings.toolbox_audience)
            client = ToolboxSyncClient(
                settings.toolbox_url, client_headers={"Authorization": auth.authorization}
            )
            try:
                _tools[name] = client.load_tool(name)
            except Exception:
                client.close()
                raise
            atexit.register(client.close)
        return _tools[name]


def _invoke(name: str, operation: str, payload: dict) -> dict:
    actor = require_identity()
    if actor.issuer == "urn:productivity-intelligence:local-demo":
        raise PermissionError("Authenticated access required")
    raw = _tool(name)(
        tenant_id=str(actor.tenant_id), subject_id=str(actor.subject_id),
        operation=operation, payload=json.dumps(payload, allow_nan=False),
    )
    rows = json.loads(raw)
    if isinstance(rows, dict):
        rows = rows.get("rows", [rows])
    if not isinstance(rows, list) or len(rows) != 1:
        raise ValueError("Invalid response")
    result = json.loads(rows[0]["result"])
    if not isinstance(result, dict):
        raise ValueError("Invalid result")
    return result


async def execute(operation: str, payload: dict) -> dict:
    """Every operation rechecks active membership inside its SQL transaction."""
    name = _SERVICES[operation.split("_", 1)[0]]
    started = time.monotonic()
    status = 503
    try:
        try:
            with runtime_span("toolbox." + operation):
                result = await run_in_threadpool(_invoke, name, operation, payload)
        except Exception:
            raise StorageUnavailable("Private storage is temporarily unavailable") from None
        if result.get("error") == "forbidden":
            status = 403
            raise PermissionError("Scope is no longer authorized")
        if name != "runtime_command" and result.get("error") in {
            "not_found", "invalid", "conflict", "expired",
        }:
            status = {"not_found": 404, "invalid": 422}.get(result["error"], 409)
            return result
        if "error" in result:
            raise StorageUnavailable("Private storage rejected the operation")
        status = 409 if result.get("conflict") else 200
        return result
    finally:
        _LOG.info("Private storage operation", extra={
            "workflow_operation": operation, "status": status,
            "latency_ms": round((time.monotonic() - started) * 1000, 2),
        })


def register_services() -> str:
    """Select dedicated ADK backends without changing public user or session IDs."""
    from productivity_intelligence.artifact_store import TenantArtifactService
    from productivity_intelligence.chat_session_store import TenantSessionService
    from productivity_intelligence.memory_store import ScopedMemoryService

    registry = get_service_registry()
    registry.register_session_service("productivity", lambda uri, **kw: TenantSessionService())
    registry.register_artifact_service("productivity", lambda uri, **kw: TenantArtifactService())
    registry.register_memory_service("productivity", lambda uri, **kw: ScopedMemoryService())
    return "productivity://private"
