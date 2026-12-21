"""Authenticated specialist mutations are proposals until an explicit HTTP decision."""

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, model_validator

from productivity_intelligence.config import settings
from productivity_intelligence.guardrails import (
    APPROVAL_TARGETS,
    DESTRUCTIVE_TOOL_ID_ARGUMENT,
    TASK_STATES,
    approval_arguments,
    enforce_destructive_confirmation,
)
from productivity_intelligence.identity import require_identity
from productivity_intelligence.runtime_store import StorageUnavailable, execute

router = APIRouter(prefix="/api/approvals", tags=["approvals"])
OperationKey = Annotated[UUID, Header(alias="Idempotency-Key")]
Target = Annotated[int, Field(strict=True, ge=1, lt=2**63)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Approve(_Strict):
    confirmation: Literal["APPROVE"]


class Decline(_Strict):
    confirmation: Literal["DECLINE"]


class Approval(_Strict):
    approval_id: UUID
    operation: str
    ids: list[Target] = Field(min_length=1, max_length=32)
    status: str | None = None
    state: Literal["pending", "approved", "declined"]
    expires_at: AwareDatetime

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
        return self


class Inbox(_Strict):
    approvals: list[Approval] = Field(max_length=50)


def approval_instruction() -> str:
    if settings.auth_mode == "disabled":
        return ""
    return (
        "Deletes and task status changes only create approval requests. "
        "For approval_required, name the exact action and target IDs, explain that no change "
        "was applied and direct the user to the approvals inbox. Chat cannot grant approval. "
        "Never retry a proposal to obtain consent or render it as a completed action."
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
            inbox = Inbox.model_validate(result)
            if any(entry.state != "pending" for entry in inbox.approvals):
                raise StorageUnavailable()
            return inbox.model_dump(mode="json")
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
        return row.model_dump(mode="json")
    except PermissionError:
        raise HTTPException(403, "Approval access denied.") from None
    except (StorageUnavailable, ValidationError):
        raise HTTPException(503, "Approval service unavailable. Refresh the inbox.") from None


async def intercept_mutations(tool: Any, args: dict[str, Any], tool_context: Any) -> dict | None:
    """A nonempty result short-circuits ADK tool execution, including on every failure path."""
    if settings.auth_mode == "disabled":
        return enforce_destructive_confirmation(tool, args, tool_context)
    operation = tool.name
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
    return await _command("action_list", {})


@router.post("/{approval_id}/approve")
async def approve(approval_id: UUID, body: Approve, key: OperationKey):
    return await _command("action_approve", {
        "approval_id": str(approval_id), "key": str(key), **body.model_dump(),
    })


@router.post("/{approval_id}/decline")
async def decline(approval_id: UUID, body: Decline, key: OperationKey):
    return await _command("action_decline", {
        "approval_id": str(approval_id), "key": str(key), **body.model_dump(),
    })
