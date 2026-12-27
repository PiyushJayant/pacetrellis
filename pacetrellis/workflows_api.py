"""HTTP commands for owner-scoped workflow runs."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import Field

from pacetrellis.api_types import ApiModel, BrowserId, OperationKey
from pacetrellis.config import settings
from pacetrellis.identity import require_identity
from pacetrellis.runtime_store import StorageUnavailable, execute
from pacetrellis.workflows import RetryWorkflow, StartWorkflow, WorkflowIds

router = APIRouter(prefix="/api/workflows", tags=["workflows"])
_ERRORS = {"forbidden": 403, "not_found": 404, "conflict": 409, "invalid": 422}
_PRIVATE = {"lease_id", "lease_until", "owner_id", "tenant_id", "subject_id"}


class _WorkflowClaim(ApiModel):
    run_id: UUID
    lease_id: UUID
    task_ids: list[BrowserId] = Field(min_length=1, max_length=4)


def _unavailable() -> HTTPException:
    return HTTPException(
        503, "Workflow storage is temporarily unavailable.", headers={"Retry-After": "5"}
    )


async def _invoke(operation: str, payload: dict) -> dict:
    if settings.auth_mode != "identity_platform" or settings.app_mode != "full":
        raise HTTPException(403, "Workflows require authenticated full mode.")
    try:
        actor = require_identity()
    except RuntimeError:
        raise HTTPException(403, "Authentication required.") from None
    if actor.role not in {"member", "admin", "owner"}:
        raise HTTPException(403, "This membership cannot manage workflows.")
    try:
        result = await execute(operation, payload)
    except PermissionError:
        raise HTTPException(403, "Workflow access denied.") from None
    except StorageUnavailable:
        raise _unavailable() from None
    if "error" in result:
        error = result["error"]
        if not isinstance(error, str) or error not in _ERRORS:
            raise _unavailable()
        raise HTTPException(_ERRORS[error], error)
    if operation == "workflow_claim" and result.get("idle") is True:
        return {"idle": True}
    try:
        run_id = str(UUID(result["run_id"]))
        if run_id != payload.get("run_id", run_id):
            raise _unavailable()
        if operation == "workflow_claim":
            # Only the database-issued fence can complete this batch. Never
            # accept worker arguments from HTTP or expose the lease to a client.
            claim = _WorkflowClaim.model_validate(result)
            if len(set(claim.task_ids)) != len(claim.task_ids):
                raise _unavailable()
            return {"run_id": run_id, "lease_id": str(claim.lease_id)}
        WorkflowIds.model_validate(result)
        goal_id = str(UUID(result["goal_id"]))
        if goal_id != payload.get("goal_id", goal_id):
            raise _unavailable()
        if not isinstance(result["state"], str) or not isinstance(result["steps"], list):
            raise _unavailable()
        if not _PRIVATE.isdisjoint(result) or any(
            not isinstance(step, dict)
            or not _PRIVATE.isdisjoint(step)
            or (
                "title" in step
                and step["title"] is not None
                and (not isinstance(step["title"], str) or len(step["title"]) > 180)
            )
            for step in result["steps"]
        ):
            raise _unavailable()
    except (ValueError, TypeError, AttributeError, KeyError):
        raise _unavailable() from None
    return result


@router.post("", status_code=201)
async def start_workflow(payload: StartWorkflow, key: OperationKey):
    return await _invoke("workflow_start", {"key": str(key), **payload.model_dump(mode="json")})


@router.get("/{run_id}")
async def get_workflow(run_id: UUID):
    return await _invoke("workflow_get", {"run_id": str(run_id)})


@router.post("/{run_id}/advance")
async def advance_workflow(run_id: UUID, payload: ApiModel | None = None):
    """Advance at most one batch. Each call independently rechecks authorization."""
    claim = await _invoke("workflow_claim", {"run_id": str(run_id)})
    if claim.get("idle"):
        return await get_workflow(run_id)
    return await _invoke("workflow_finish", claim)


@router.post("/{run_id}/retry")
async def retry_workflow(run_id: UUID, payload: RetryWorkflow, key: OperationKey):
    return await _invoke(
        "workflow_retry", {"run_id": str(run_id), "key": str(key), "version": payload.version}
    )
