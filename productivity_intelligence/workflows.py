"""Owner commands for versioned task dependency workflows."""

from __future__ import annotations

from graphlib import CycleError, TopologicalSorter
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from productivity_intelligence.config import settings
from productivity_intelligence.identity import require_identity
from productivity_intelligence.runtime_store import StorageUnavailable, execute

router = APIRouter(prefix="/api/workflows", tags=["workflows"])
PositiveId = Annotated[int, Field(strict=True, gt=0, le=2**63 - 1)]
OperationKey = Annotated[UUID, Header(alias="Idempotency-Key")]
_ERRORS = {"forbidden": 403, "not_found": 404, "conflict": 409, "invalid": 422}
_PRIVATE = {"lease_id", "lease_until", "owner_id", "tenant_id", "subject_id"}


class _Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Step(_Payload):
    task_id: PositiveId
    depends_on: list[PositiveId] = Field(default_factory=list, max_length=31)


class StartWorkflow(_Payload):
    goal_id: UUID
    steps: list[Step] = Field(min_length=1, max_length=32)
    max_parallel: int = Field(strict=True, ge=1, le=4, default=2)
    max_attempts: int = Field(strict=True, ge=1, le=5, default=3)

    @field_validator("steps")
    @classmethod
    def validate_dependencies(cls, steps: list[Step]) -> list[Step]:
        graph = {step.task_id: step.depends_on for step in steps}
        if len(graph) != len(steps):
            raise ValueError("Each task may appear only once.")
        for parents in graph.values():
            if len(set(parents)) != len(parents) or not set(parents) <= graph.keys():
                raise ValueError("Dependencies must be unique tasks in this workflow.")
        try:
            TopologicalSorter(graph).prepare()
        except CycleError:
            raise ValueError("Task dependencies contain a cycle.") from None
        return steps


class RetryWorkflow(_Payload):
    version: PositiveId


class _Claim(_Payload):
    run_id: UUID
    lease_id: UUID
    task_ids: list[PositiveId] = Field(min_length=1, max_length=4)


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
            claim = _Claim.model_validate(result)
            if len(set(claim.task_ids)) != len(claim.task_ids):
                raise _unavailable()
            return {"run_id": run_id, "lease_id": str(claim.lease_id)}
        if type(result.get("version")) is not int or result["version"] < 1:
            raise _unavailable()
        goal_id = str(UUID(result["goal_id"]))
        if goal_id != payload.get("goal_id", goal_id):
            raise _unavailable()
        if not isinstance(result["state"], str) or not isinstance(result["steps"], list):
            raise _unavailable()
        if not _PRIVATE.isdisjoint(result) or any(
            not isinstance(step, dict) or not _PRIVATE.isdisjoint(step) for step in result["steps"]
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
async def advance_workflow(run_id: UUID, payload: _Payload | None = None):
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
