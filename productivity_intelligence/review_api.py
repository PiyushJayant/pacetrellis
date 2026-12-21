"""Run an explicitly requested goal review through two fixed, read-only specialists.

Decision: SQL owns the lease, observations and join. The API can schedule two
observations concurrently but cannot submit evidence or choose a new specialist.
After a timeout the caller may inspect the review and retry when its lease expires.
"""

import asyncio
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, model_validator

from productivity_intelligence.config import settings
from productivity_intelligence.identity import require_identity
from productivity_intelligence.runtime_store import StorageUnavailable, execute

router = APIRouter(prefix="/api/reviews", tags=["reviews"])
_ADVANCE_SECONDS = 20  # Leave headroom inside the database's 30-second lease.
_ERRORS = {"invalid": 422, "not_found": 404, "forbidden": 403, "conflict": 409, "expired": 409}
Count = Annotated[int, Field(strict=True, ge=0, lt=2**63)]


class _Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StartReview(_Payload):
    goal_id: UUID


class _Claim(_Payload):
    review_id: UUID
    lease_id: UUID


class _Tasks(_Payload):
    total: int = Field(strict=True, ge=1, le=32)
    done: Count
    missing: Count
    remaining: Count


class _Calendar(_Payload):
    events: Count
    deadline_conflicts: Count


class Review(_Payload):
    review_id: UUID
    goal_id: UUID
    goal_version: int = Field(strict=True, ge=1)
    revision: int = Field(strict=True, ge=1, le=32)
    state: Literal["pending", "running", "completed", "cancelled", "failed", "stale"]
    attempts: int = Field(strict=True, ge=0, le=3)
    deadline: AwareDatetime
    tasks: _Tasks | None
    calendar: _Calendar | None
    recommendation: Literal[
        "inspect_missing", "verify_completion", "reschedule", "split_work", "continue"
    ] | None

    @model_validator(mode="after")
    def check_evidence(self):
        parts = (self.tasks, self.calendar, self.recommendation)
        if any((part is not None) != (self.state == "completed") for part in parts):
            raise ValueError("Only a completed review has evidence")
        t = self.tasks
        if t and t.done + t.missing + t.remaining != t.total:
            raise ValueError("Inconsistent task observations")
        return self


def _unavailable() -> HTTPException:
    return HTTPException(503, "Review unavailable. Check the latest state before retrying.")


async def _command(op: str, payload: dict) -> dict:
    if settings.auth_mode != "identity_platform" or settings.app_mode != "full":
        raise HTTPException(403, "Authenticated full mode required.")
    try:
        actor = require_identity()
    except RuntimeError:
        raise HTTPException(403, "Authentication required.") from None
    if actor.role not in {"owner", "admin", "member"}:
        raise HTTPException(403, "Review access denied.")
    try:
        result = await execute(op, payload)
        if not isinstance(result, dict):
            raise _unavailable()
        if "error" in result:
            error = result["error"]
            if isinstance(error, str) and error in _ERRORS:
                raise HTTPException(_ERRORS[error], error)
            raise _unavailable()
        if op in {"review_tasks", "review_calendar"}:
            if set(result) != {"recorded"} or result["recorded"] is not True:
                raise _unavailable()
            return result
        if op == "review_claim":
            if set(result) == {"idle"} and result["idle"] is True:
                return result
            row = _Claim.model_validate(result).model_dump(mode="json")
        else:
            row = Review.model_validate(result).model_dump(mode="json")
        for field in ("review_id", "goal_id"):
            if field in payload and row[field] != payload[field]:
                raise _unavailable()
        return row
    except PermissionError:
        raise HTTPException(403, "Review access denied.") from None
    except (StorageUnavailable, ValidationError):
        raise _unavailable() from None


@router.post("", status_code=201)
async def start_review(body: StartReview, key: Annotated[UUID, Header(alias="Idempotency-Key")]):
    return await _command("review_start", {"goal_id": str(body.goal_id), "key": str(key)})


@router.get("/{review_id}")
async def get_review(review_id: UUID):
    return await _command("review_get", {"review_id": str(review_id)})


@router.post("/{review_id}/advance")
async def advance_review(review_id: UUID, body: _Payload | None = None):
    try:
        async with asyncio.timeout(_ADVANCE_SECONDS):
            claim = await _command("review_claim", {"review_id": str(review_id)})
            if claim.get("idle"):
                return await get_review(review_id)
            # Wait for both replies. A partial observation can never authorize the join.
            replies = await asyncio.gather(
                _command("review_tasks", claim),
                _command("review_calendar", claim),
                return_exceptions=True,
            )
            for reply in replies:
                if isinstance(reply, BaseException):
                    raise reply
            return await _command("review_finish", claim)
    except TimeoutError:
        raise _unavailable() from None


@router.post("/{review_id}/cancel")
async def cancel_review(review_id: UUID, body: _Payload | None = None):
    return await _command("review_cancel", {"review_id": str(review_id)})


async def read_goal_review(review_id: str) -> dict:
    """Read the current user's existing review by UUID and return its aggregate observations."""
    try:
        result = await get_review(UUID(review_id))
    except (HTTPException, TypeError, ValueError, AttributeError):
        return {"state": "unavailable"}
    if result["state"] != "completed":
        return {"state": result["state"]}
    return {
        name: result[name]
        for name in ("state", "deadline", "tasks", "calendar", "recommendation")
    }
