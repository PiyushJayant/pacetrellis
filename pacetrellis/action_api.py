"""Receipt-backed task and note creates and explicit decisions for sensitive mutations."""

import json
from datetime import UTC, date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException
from pydantic import AwareDatetime, Field, ValidationError, model_validator

from pacetrellis.api_types import ApiModel, BrowserId, OperationKey
from pacetrellis.config import settings
from pacetrellis.guardrails import (
    APPROVAL_TARGETS,
    DESTRUCTIVE_TOOL_ID_ARGUMENT,
    TASK_STATES,
    approval_arguments,
    enforce_destructive_confirmation,
)
from pacetrellis.identity import (
    current_subject_token,
    current_tenant_token,
    require_identity,
)
from pacetrellis.runtime_store import StorageUnavailable, execute

router = APIRouter(prefix="/api/approvals", tags=["approvals"])
creation_router = APIRouter(prefix="/api/creations", tags=["creations"])


class _TaskCreate(ApiModel):
    title: str = Field(min_length=1, max_length=256, pattern=r"\S")
    description: str = Field(max_length=4096)
    priority: Literal["low", "medium", "high"]
    due_date: str = Field(pattern=r"^(?:[0-9]{4}-[0-9]{2}-[0-9]{2})?$")
    due_at: str = Field(
        pattern=r"^(?:[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
        r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9]))?$"
    )

    @model_validator(mode="after")
    def normalize_deadline(self):
        if self.due_date:
            date.fromisoformat(self.due_date)
        if self.due_at:
            instant = datetime.fromisoformat(self.due_at)
            try:
                local = instant.astimezone(ZoneInfo(settings.default_timezone))
                utc = instant.astimezone(UTC)
            except OverflowError:
                raise ValueError("Deadline outside the supported date range") from None
            if self.due_date and local.date().isoformat() != self.due_date:
                raise ValueError("Inconsistent deadlines")
            self.due_date = local.date().isoformat()
            self.due_at = utc.isoformat().replace("+00:00", "Z")
        return self


class _NoteCreate(ApiModel):
    title: str = Field(min_length=1, max_length=256, pattern=r"\S")
    content: str = Field(min_length=1, max_length=65536, pattern=r"\S")
    tags: str = Field(max_length=1024)


class _Receipt(ApiModel):
    id: BrowserId
    key: UUID
    operation: Literal["create_task", "create_note"]
    replayed: bool = Field(strict=True)


class TaskItem(ApiModel):
    operation: Literal["create_task"]
    args: _TaskCreate


class NoteItem(ApiModel):
    operation: Literal["create_note"]
    args: _NoteCreate


class CreateBatch(ApiModel):
    items: list[Annotated[TaskItem | NoteItem, Field(discriminator="operation")]] = Field(
        min_length=1, max_length=32,
    )


class _Created(ApiModel):
    operation: Literal["create_task", "create_note"]
    id: BrowserId


class _BatchReceipt(ApiModel):
    key: UUID
    items: list[_Created] = Field(min_length=1, max_length=32)
    replayed: bool = Field(strict=True)


@creation_router.post("")
async def create_batch(batch: CreateBatch, key: OperationKey):
    """One ordered, atomic command for explicit user input, outside model tool calls."""
    try:
        try:
            actor = require_identity()
        except RuntimeError:
            raise PermissionError from None
        if (
            settings.auth_mode != "identity_platform" or settings.app_mode != "full"
            or actor.role not in {"owner", "admin", "member"}
        ):
            raise PermissionError
        items = batch.model_dump(mode="json")["items"]
        if any("\x00" in v for item in items for v in item["args"].values()):
            raise HTTPException(422, "Invalid item.")
        result = await execute("create_batch", {
            "key": str(key), "args": items, "tenant_token": current_tenant_token(),
            "subject_token": current_subject_token(),
        })
        if result == {"error": "conflict"}:
            raise HTTPException(409, "This key already identifies another creation.")
        if result == {"error": "invalid"}:
            raise HTTPException(422, "Invalid or oversized batch.")
        receipt = _BatchReceipt.model_validate(result)
        if (
            receipt.key != key
            or [r.operation for r in receipt.items] != [item.operation for item in batch.items]
            or len({(r.operation, r.id) for r in receipt.items}) != len(items)
        ):
            raise StorageUnavailable()
        return receipt.model_dump(exclude={"key"})
    except PermissionError:
        raise HTTPException(403, "Creation access denied.") from None
    except (ValidationError, StorageUnavailable):
        raise HTTPException(
            503,
            "Cannot verify batch. Retry with the original key within 720 hours, "
            "or reconcile stored items after receipt expiry.",
        ) from None


async def _create(operation: str, args: dict[str, Any]) -> dict:
    actor = require_identity()
    if (
        settings.auth_mode != "identity_platform" or settings.app_mode != "full"
        or actor.role not in {"owner", "admin", "member"} or actor.creation_namespace is None
    ):
        raise PermissionError
    model = _TaskCreate if operation == "create_task" else _NoteCreate
    values = model.model_validate(args, strict=True).model_dump()
    if any("\x00" in value for value in values.values()):
        raise ValueError("Invalid text")
    # An explicit HTTP key buys one effect across retries. Without one, preserve
    # multi-item turns while collapsing identical calls inside this single request.
    key = actor.creation_key or uuid5(
        actor.creation_namespace, json.dumps([operation, values], sort_keys=True)
    )
    result = await execute(operation, {
        "key": str(key), "args": values, "tenant_token": current_tenant_token(),
        "subject_token": current_subject_token(),
    })
    if result == {"error": "conflict"}:
        return {"status": "blocked", "message": "Create request conflicts with a prior action."}
    receipt = _Receipt.model_validate(result)
    if receipt.operation != operation or receipt.key != key:
        raise StorageUnavailable()
    if receipt.replayed:
        return {
            "id": receipt.id, "replayed": True,
            "message": "This creation was already recorded. No additional item was created.",
        }
    created = {"id": receipt.id, "title": values["title"]}
    if operation == "create_note":
        return dict(
            created, content_preview=values["content"][:180], tags=values["tags"] or "No tags"
        )
    local = None
    if values["due_at"]:
        local = datetime.fromisoformat(values["due_at"]).astimezone(
            ZoneInfo(settings.default_timezone)
        ).strftime("%Y-%m-%d %H:%M")
    return dict(
        created, priority=values["priority"], status="pending", due_date=values["due_date"] or None,
        due_at_local=local, due_timezone=settings.default_timezone,
    )


class Approve(ApiModel):
    confirmation: Literal["APPROVE"]


class DeclineApproval(ApiModel):
    confirmation: Literal["DECLINE"]


class TargetSummary(ApiModel):
    id: BrowserId
    title: str | None = Field(default=None, max_length=180)
    kind: Literal["task", "note", "event"] | None = None


class Approval(ApiModel):
    approval_id: UUID
    operation: str
    ids: list[BrowserId] = Field(min_length=1, max_length=32)
    status: str | None = None
    state: Literal["pending", "approved", "declined"]
    expires_at: AwareDatetime
    targets: list[TargetSummary] | None = Field(default=None, max_length=32)

    @model_validator(mode="after")
    def validate_scope(self):
        field = APPROVAL_TARGETS.get(self.operation)
        if not field or len(set(self.ids)) != len(self.ids):
            raise ValueError("Invalid operation or duplicate targets")
        if not field.endswith("_ids") and len(self.ids) != 1:
            raise ValueError("Invalid target count")
        if self.operation in DESTRUCTIVE_TOOL_ID_ARGUMENT:
            if self.status is not None:
                raise ValueError("Unexpected status")
        elif self.status not in TASK_STATES:
            raise ValueError("Invalid status")
        if self.targets is not None and [t.id for t in self.targets] != self.ids:
            raise ValueError("Inconsistent target summaries")
        return self


class ApprovalInbox(ApiModel):
    approvals: list[Approval] = Field(max_length=50)


def approval_instruction() -> str:
    if settings.auth_mode == "disabled":
        return "Delete records only after the user explicitly confirms the exact target IDs."
    return (
        "Deletes and task status changes only create approval requests. "
        "Name the exact requested action and target IDs. Direct the user to Approvals. "
        "Chat cannot grant approval. "
        "Never retry a proposal to obtain consent."
    )


async def _command(operation: str, payload: dict) -> dict:
    try:
        if (
            settings.auth_mode != "identity_platform"
            or settings.app_mode != "full"
            or require_identity().role not in {"owner", "admin", "member"}
        ):
            raise PermissionError
    except (PermissionError, RuntimeError):
        raise HTTPException(403, "Approval access denied.") from None
    try:
        result = await execute(operation, payload)
        if "error" in result:
            code = {"not_found": 404, "expired": 409, "conflict": 409, "invalid": 422}.get(
                result["error"]
            )
            if code:
                raise HTTPException(code, "Action unavailable. Refresh the approvals inbox.")
            raise StorageUnavailable()
        if operation == "action_list":
            inbox = ApprovalInbox.model_validate(result)
            if any(entry.state != "pending" for entry in inbox.approvals):
                raise StorageUnavailable()
            items = []
            for entry in inbox.approvals:
                data = entry.model_dump(mode="json")
                if entry.targets is None:
                    data.pop("targets", None)
                items.append(data)
            return {"approvals": items}
        row = Approval.model_validate(result)
        if operation == "action_propose":
            if (
                row.state != "pending" or row.operation != payload["operation"]
                or row.ids != payload["ids"] or row.status != payload.get("status")
            ):
                raise StorageUnavailable()
        else:
            expected = "approved" if operation == "action_approve" else "declined"
            if row.state != expected or str(row.approval_id) != payload["approval_id"]:
                raise StorageUnavailable()
        data = row.model_dump(mode="json")
        if row.targets is None:
            data.pop("targets", None)
        return data
    except PermissionError:
        raise HTTPException(403, "Approval access denied.") from None
    except (StorageUnavailable, ValidationError):
        raise HTTPException(503, "Approval service unavailable. Refresh the inbox.") from None


async def intercept_mutations(tool: Any, args: dict[str, Any], tool_context: Any) -> dict | None:
    """A nonempty result short-circuits ADK tool execution, including on every failure path."""
    if settings.auth_mode == "disabled":
        return enforce_destructive_confirmation(tool, args, tool_context)
    operation = tool.name
    if operation in {"create_task", "create_note"}:
        try:
            return await _create(operation, args)
        except Exception:
            # The write may have committed before a lost reply. Never retry raw SQL.
            return {
                "status": "blocked",
                "message": "Creation could not be confirmed. Check your items before retrying.",
            }
    if operation not in APPROVAL_TARGETS:
        return None
    try:
        proposal = await _command("action_propose", approval_arguments(operation, args))
    except Exception:
        # Never let a failed proposal fall through to a raw mutation or expose provider output.
        return {
            "status": "blocked",
            "message": "No change was applied. Check the approvals inbox before trying again.",
        }
    return {
        "status": "approval_required",
        "proposal": proposal,
        "message": "No change was applied. Review this request in the approvals inbox.",
    }


@router.get("")
async def list_approvals():
    return await _command("action_list", {"include_targets": True})


@router.post("/{approval_id}/approve")
async def approve(approval_id: UUID, body: Approve, key: OperationKey):
    return await _command("action_approve", {
        "approval_id": str(approval_id), "key": str(key), **body.model_dump(),
    })


@router.post("/{approval_id}/decline")
async def decline(approval_id: UUID, body: DeclineApproval, key: OperationKey):
    return await _command("action_decline", {
        "approval_id": str(approval_id), "key": str(key), **body.model_dump(),
    })
