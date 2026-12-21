"""Load private AlloyDB Toolbox operations with request-scoped identity."""

import atexit
import inspect
import logging
import threading

from toolbox_core import ToolboxSyncClient

from productivity_intelligence.config import settings
from productivity_intelligence.google_auth_headers import RefreshingGoogleAuthHeaders
from productivity_intelligence.identity import (
    current_subject_id,
    current_subject_token,
    current_tenant_id,
    current_tenant_token,
)

LOGGER = logging.getLogger(__name__)

# Treat the remote manifest as input. Only these operations and arguments
# may reach ADK, even if an administrator changes a server-side toolset.
_PUBLIC_ARGUMENTS = {
    "task-tools": {
        "create_task": {"title", "description", "priority", "due_date", "due_at"},
        "list_tasks": {"status"},
        "update_task_status": {"task_id", "status"},
        "update_tasks_status": {"task_ids", "status"},
        "delete_task": {"task_id"},
        "delete_tasks": {"task_ids"},
    },
    "notes-tools": {
        "create_note": {"title", "content", "tags"},
        "search_notes_semantic": {"query"},
        "list_notes": {"tag"},
        "delete_note": {"note_id"},
        "delete_notes": {"note_ids"},
    },
    "calendar-tools": {
        "create_event": {"title", "date", "time", "duration_minutes", "description"},
        "list_events": {"date"},
        "delete_event": {"event_id"},
        "delete_events": {"event_ids"},
    },
}


_toolbox_headers = (
    RefreshingGoogleAuthHeaders(audience=settings.toolbox_audience)
    if settings.toolbox_audience
    else None
)
_toolbox_clients: list[ToolboxSyncClient] = []
_toolbox_clients_lock = threading.Lock()


def close_toolbox_clients() -> None:
    """Close long-lived Toolbox transports during orderly process shutdown."""
    with _toolbox_clients_lock:
        clients = list(_toolbox_clients)
        _toolbox_clients.clear()
    for client in clients:
        try:
            client.close()
        except Exception:  # pragma: no cover - best-effort shutdown
            LOGGER.exception("Failed to close a Toolbox client cleanly")


atexit.register(close_toolbox_clients)


def load_toolset(toolset_name: str):
    """Return a fully bound toolset or disable the entire specialist."""
    expected = _PUBLIC_ARGUMENTS[toolset_name]
    toolbox = None
    try:
        client_headers = None
        if _toolbox_headers is not None:
            client_headers = {"Authorization": _toolbox_headers.authorization}
        toolbox = ToolboxSyncClient(settings.toolbox_url, client_headers=client_headers)
        remote = toolbox.load_toolset(toolset_name)
        if len(remote) != len(expected) or {t.__name__ for t in remote} != expected.keys():
            raise ValueError("unexpected Toolbox tool inventory")
        tools = []
        for tool in remote:
            # bind_params rejects missing parameters. Pass callables so the
            # identity is resolved inside each invocation, never at startup.
            bindings = {"tenant_id": current_tenant_id, "subject_id": current_subject_id}
            if tool.__name__.startswith("create_"):
                bindings.update(
                    tenant_token=current_tenant_token,
                    subject_token=current_subject_token,
                )
            bound = tool.bind_params(bindings)
            if set(inspect.signature(bound).parameters) != expected[tool.__name__]:
                raise ValueError(f"unexpected arguments for {tool.__name__}")
            tools.append(bound)
        # Toolbox tools use their client's background event loop and HTTP session
        # at invocation time. Keep the owning client alive for the process lifetime.
        with _toolbox_clients_lock:
            _toolbox_clients.append(toolbox)
        toolbox = None
        return tools
    except Exception as exc:  # pragma: no cover - startup resilience
        LOGGER.warning(
            "Cannot load Toolbox toolset %s (%s)",
            toolset_name,
            type(exc).__name__,
        )
        return None
    finally:
        if toolbox is not None:
            toolbox.close()
