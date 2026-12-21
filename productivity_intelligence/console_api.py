"""Serve a data-free shell with private goal and open-task projections."""

from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response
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


BrowserTaskId = Annotated[int, Field(strict=True, ge=1, le=2**53 - 1)]


class TaskQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    before_id: int | None = Field(default=None, ge=1, le=2**53 - 1)


class TaskChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: BrowserTaskId
    title: str = Field(min_length=1, max_length=180)
    status: Literal["pending", "in_progress"]


class TaskPage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tasks: list[TaskChoice] = Field(max_length=20)
    next_before_id: BrowserTaskId | None


@router.get("/console", include_in_schema=False)
async def shell():
    return FileResponse(_ASSETS / "index.html", headers=_HEADERS, media_type="text/html")


@router.get("/console/console.css", include_in_schema=False)
async def stylesheet():
    return FileResponse(_ASSETS / "console.css", headers=_HEADERS, media_type="text/css")


@router.get("/console/console.js", include_in_schema=False)
async def javascript():
    return FileResponse(_ASSETS / "console.js", headers=_HEADERS, media_type="text/javascript")


def _require_console_member() -> None:
    if settings.app_mode != "full" or settings.auth_mode != "identity_platform":
        raise HTTPException(403, "Sign-in required.")
    try:
        actor = require_identity()
    except RuntimeError:
        raise HTTPException(403, "Sign-in required.") from None
    if actor.role not in {"member", "admin", "owner"}:
        raise HTTPException(403, "Access denied.")


@router.get("/api/console/overview", response_model=Overview)
async def overview(response: Response):
    _require_console_member()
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


@router.get("/api/console/tasks", response_model=TaskPage)
async def open_tasks(response: Response, query: Annotated[TaskQuery, Query()]):
    """Page through open tasks. Goal creation independently verifies all IDs again."""
    _require_console_member()
    try:
        page = TaskPage.model_validate(
            await execute("console_tasks", query.model_dump(exclude_none=True))
        )
        ids = [task.task_id for task in page.tasks]
        if ids != sorted(set(ids), reverse=True):
            raise StorageUnavailable()
        if ids and query.before_id is not None and ids[0] >= query.before_id:
            raise StorageUnavailable()
        if page.next_before_id is not None and (
            len(ids) != 20 or page.next_before_id != ids[-1]
        ):
            raise StorageUnavailable()
    except PermissionError:
        raise HTTPException(403, "Access denied.") from None
    except (StorageUnavailable, ValidationError):
        raise HTTPException(503, "Task list temporarily unavailable.") from None
    response.headers["Cache-Control"] = "private, no-store"
    return page
