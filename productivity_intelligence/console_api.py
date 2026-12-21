"""Serve a data-free console shell and a separately authorized goal overview."""

from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import FileResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from productivity_intelligence.config import settings
from productivity_intelligence.identity import require_identity
from productivity_intelligence.runtime_store import StorageUnavailable, execute

router = APIRouter(tags=["console"])
_ASSETS = Path(__file__).with_name("console")
_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "font-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; "
        "form-action 'none'; object-src 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Resource-Policy": "same-origin",
}


class GoalSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal_id: UUID
    run_id: UUID | None
    version: int = Field(ge=1, strict=True)
    outcome: str = Field(min_length=1, max_length=500)
    state: Literal["active", "paused", "completed", "cancelled", "failed"]
    deadline: AwareDatetime
    done_count: int = Field(ge=0, le=32, strict=True)
    total: int = Field(ge=1, le=32, strict=True)
    blocker: Literal["missing_task", "overdue"] | None
    checks_left: int = Field(ge=0, le=1000, strict=True)


class Overview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goals: list[GoalSummary] = Field(max_length=100)
    updated_at: AwareDatetime


@router.get("/console", include_in_schema=False)
async def shell():
    return FileResponse(_ASSETS / "index.html", headers=_HEADERS, media_type="text/html")


@router.get("/console/console.css", include_in_schema=False)
async def stylesheet():
    return FileResponse(_ASSETS / "console.css", headers=_HEADERS, media_type="text/css")


@router.get("/console/console.js", include_in_schema=False)
async def javascript():
    return FileResponse(_ASSETS / "console.js", headers=_HEADERS, media_type="text/javascript")


@router.get("/api/console/overview", response_model=Overview)
async def overview(response: Response):
    if settings.app_mode != "full" or settings.auth_mode != "identity_platform":
        raise HTTPException(403, "Sign-in required.")
    try:
        actor = require_identity()
    except RuntimeError:
        raise HTTPException(403, "Sign-in required.") from None
    if actor.role not in {"member", "admin", "owner"}:
        raise HTTPException(403, "Access denied.")
    try:
        result = Overview.model_validate(await execute("console_overview", {}))
        if any(goal.done_count > goal.total for goal in result.goals):
            raise StorageUnavailable()
    except PermissionError:
        raise HTTPException(403, "Access denied.") from None
    except (StorageUnavailable, ValidationError):
        raise HTTPException(503, "Goal overview temporarily unavailable.") from None
    response.headers["Cache-Control"] = "private, no-store"
    return result
