"""Owner-scoped task goals. Workflow commands never enter an ADK toolset."""

from __future__ import annotations

import atexit
import json
import logging
import threading
import time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import AwareDatetime, BaseModel, Field, StringConstraints, field_validator
from toolbox_core import ToolboxSyncClient

from productivity_intelligence.api_types import ApiModel, BrowserId
from productivity_intelligence.config import settings
from productivity_intelligence.google_auth_headers import RefreshingGoogleAuthHeaders
from productivity_intelligence.identity import require_identity
from productivity_intelligence.runtime_tracing import runtime_span

_LOG = logging.getLogger(__name__)
_ERRORS = {"forbidden": 403, "not_found": 404, "conflict": 409, "invalid": 422, "expired": 409}


class _NotificationIds(BaseModel):
    version: BrowserId


class _GoalIds(BaseModel):
    """Validate identifiers in SQL snapshots without changing the public response."""

    version: BrowserId
    task_ids: list[BrowserId] = Field(default_factory=list, max_length=32)
    done_ids: list[BrowserId] = Field(default_factory=list, max_length=32)
    approval_task_id: BrowserId | None = None
    approval_expires_at: AwareDatetime | None = None
    notifications: list[_NotificationIds] = Field(default_factory=list, max_length=25)


class _Plan(ApiModel):
    outcome: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    deadline: AwareDatetime

    @field_validator("outcome", "source_request", check_fields=False)
    @classmethod
    def postgres_text(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Null characters cannot be stored")
        return value

    @field_validator("deadline", mode="before")
    @classmethod
    def timestamp(cls, value):
        if not isinstance(value, str) or "T" not in value:
            raise ValueError("Use an ISO 8601 timestamp with an offset")
        return value


class CreateGoal(_Plan):
    source_request: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)
    ]
    task_ids: list[BrowserId] = Field(min_length=1, max_length=32)
    check_interval_seconds: int = Field(strict=True, ge=60, le=86400, default=3600)
    max_checks: int = Field(strict=True, ge=1, le=1000, default=100)

    @field_validator("task_ids")
    @classmethod
    def unique_steps(cls, ids: list[int]) -> list[int]:
        if len(set(ids)) != len(ids):
            raise ValueError("Task IDs must be unique")
        return ids


class UpdateGoal(_Plan):
    action: Literal["update"]
    version: BrowserId


class Transition(ApiModel):
    action: Literal["pause", "resume", "cancel", "complete"]
    version: BrowserId


class ProposeTaskCompletion(ApiModel):
    action: Literal["propose"]
    version: BrowserId
    task_id: BrowserId


class ApproveTaskCompletion(ApiModel):
    action: Literal["approve"]
    version: BrowserId
    task_id: BrowserId
    approval_id: UUID
    confirmation: Literal["MARK_TASK_DONE"]


_lock = threading.Lock()
_command = None


def _tool():
    global _command
    with _lock:
        if _command is None:
            auth = RefreshingGoogleAuthHeaders(audience=settings.toolbox_audience)
            client = ToolboxSyncClient(
                settings.toolbox_url, client_headers={"Authorization": auth.authorization}
            )
            try:
                _command = client.load_tool("task_goal_command")
            except Exception:
                client.close()
                raise
            atexit.register(client.close)
        return _command


def _decode(raw: str, operation: str, payload: dict) -> dict:
    rows = json.loads(raw)
    if isinstance(rows, dict):
        rows = rows.get("rows", [rows])
    if not isinstance(rows, list) or len(rows) != 1:
        raise ValueError("Expected one command result")
    result = json.loads(rows[0]["result"])
    if not isinstance(result, dict):
        raise ValueError("Invalid command response")
    if "error" in result:
        return {"error": result["error"]}
    if operation == "claim":
        if result.get("idle") is True:
            return {"idle": True}
        return {key: str(UUID(result[key])) for key in ("goal_id", "lease_id")}
    goal_id = str(UUID(result["goal_id"]))
    internal = {"lease_id", "lease_until", "last_checkpoint", "tenant_id", "owner_id"}
    if goal_id != payload.get("goal_id", goal_id) or not internal.isdisjoint(result):
        raise ValueError("Unexpected task goal")
    # Keep legacy keys on the wire and give readers explicit ID and time fields.
    for column, field in (
        ("approval_task", "approval_task_id"), ("approval_expires", "approval_expires_at"),
    ):
        if column in result:
            if field in result and result[field] != result[column]:
                raise ValueError("Conflicting approval fields")
            result[field] = result[column]
    _GoalIds.model_validate(result)
    return result


def invoke(operation: str, payload: dict) -> dict:
    """Bind both identifiers at each call. SQL rechecks access and owns the transaction."""
    if settings.auth_mode != "identity_platform" or settings.app_mode != "full":
        raise HTTPException(403, "Task goals require authenticated full mode.")
    try:
        identity = require_identity()
    except RuntimeError as exc:
        raise HTTPException(403, "Task goals require authentication.") from exc
    if identity.role not in {"member", "admin", "owner"}:
        raise HTTPException(403, "This membership cannot manage task goals.")
    started = time.monotonic()
    status = 503
    try:
        with runtime_span("toolbox.goal." + operation):
            raw = _tool()(
                tenant_id=str(identity.tenant_id),
                subject_id=str(identity.subject_id),
                operation=operation,
                payload=json.dumps(payload),
            )
        result = _decode(raw, operation, payload)
        status = _ERRORS[result["error"]] if "error" in result else 200
    except Exception as exc:
        # Keep transport exceptions, SQL details and user text out of responses and logs.
        raise HTTPException(
            503, "Task goals are temporarily unavailable.", headers={"Retry-After": "5"}
        ) from exc
    finally:
        _LOG.info(
            "Task goal command %s",
            operation,
            extra={
                "status": status,
                "workflow_operation": operation,
                "latency_ms": round((time.monotonic() - started) * 1000, 2),
            },
        )
    if status != 200:
        raise HTTPException(status, result["error"])
    return result
