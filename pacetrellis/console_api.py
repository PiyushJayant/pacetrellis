"""Serve a data-free shell with private goal and open-task projections."""

from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response
from fastapi import Path as ApiPath
from fastapi.responses import FileResponse
from pydantic import AwareDatetime, Field, ValidationError

from pacetrellis.api_types import BROWSER_ID_LIMIT, ApiModel, BrowserId
from pacetrellis.config import settings
from pacetrellis.identity import require_identity
from pacetrellis.runtime_store import StorageUnavailable, execute

router = APIRouter(tags=["console"])
_ASSETS = Path(__file__).with_name("console")
_FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40">'
    '<rect width="40" height="40" rx="11" fill="#0c6257"/>'
    '<path d="M9 20l7 7 15-15" stroke="#e1ffd0" stroke-width="4" fill="none"/>'
    '<path d="M22 29l9-9" stroke="#a8e7ca" stroke-width="3"/>'
    "</svg>"
)
_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "font-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; "
        "form-action 'none'; object-src 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Permissions-Policy": "camera=(), microphone=(self), geolocation=()",
    "Cross-Origin-Resource-Policy": "same-origin",
}


class GoalSummary(ApiModel):
    goal_id: UUID
    run_id: UUID | None
    version: BrowserId
    outcome: str = Field(min_length=1, max_length=500)
    state: Literal["active", "paused", "completed", "cancelled", "failed"]
    deadline: AwareDatetime
    done_count: int = Field(ge=0, le=32, strict=True)
    total: int = Field(ge=1, le=32, strict=True)
    blocker: Literal["missing_task", "overdue"] | None
    checks_left: int = Field(ge=0, le=1000, strict=True)


class Overview(ApiModel):
    goals: list[GoalSummary] = Field(max_length=100)
    updated_at: AwareDatetime


class TaskQuery(ApiModel):
    before_id: int | None = Field(default=None, ge=1, le=BROWSER_ID_LIMIT - 1)


class TaskChoice(ApiModel):
    task_id: BrowserId
    title: str = Field(min_length=1, max_length=180)
    status: Literal["pending", "in_progress"]


class TaskPage(ApiModel):
    tasks: list[TaskChoice] = Field(max_length=20)
    next_before_id: BrowserId | None


class GoalTaskItem(ApiModel):
    task_id: BrowserId
    title: str | None = Field(default=None, max_length=180)
    status: Literal["pending", "in_progress", "done", "missing"]


class GoalTasks(ApiModel):
    goal_id: UUID
    tasks: list[GoalTaskItem] = Field(max_length=32)


class NoteDetail(ApiModel):
    note_id: BrowserId
    title: str = Field(max_length=256)
    content: str = Field(max_length=65536)
    tags: str = Field(max_length=1024)
    created_at: AwareDatetime


@router.get("/console", include_in_schema=False)
async def shell():
    return FileResponse(_ASSETS / "index.html", headers=_HEADERS, media_type="text/html")


@router.get("/console/console.css", include_in_schema=False)
async def stylesheet():
    return FileResponse(_ASSETS / "console.css", headers=_HEADERS, media_type="text/css")


@router.get("/console/console.js", include_in_schema=False)
async def javascript():
    return FileResponse(_ASSETS / "console.js", headers=_HEADERS, media_type="text/javascript")


@router.get("/console/favicon.svg", include_in_schema=False)
async def favicon():
    return Response(content=_FAVICON_SVG, media_type="image/svg+xml", headers=_HEADERS)


@router.get("/favicon.ico", include_in_schema=False)
async def favicon_ico():
    return Response(status_code=204, headers=_HEADERS)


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


@router.get("/api/console/goals/{goal_id}/tasks", response_model=GoalTasks)
async def goal_tasks(goal_id: UUID, response: Response):
    """Return owner-scoped task names and statuses for one goal in plan order."""
    _require_console_member()
    try:
        raw = await execute("console_goal_tasks", {"goal_id": str(goal_id)})
        if raw.get("error") == "not_found":
            raise HTTPException(404, "Goal not found.")
        if "error" in raw:
            raise StorageUnavailable()
        result = GoalTasks.model_validate(raw)
        if result.goal_id != goal_id:
            raise StorageUnavailable()
    except PermissionError:
        raise HTTPException(403, "Access denied.") from None
    except (StorageUnavailable, ValidationError):
        raise HTTPException(503, "Goal tasks temporarily unavailable.") from None
    response.headers["Cache-Control"] = "private, no-store"
    return result


@router.get("/api/console/notes/{note_id}", response_model=NoteDetail)
async def note_detail(
    note_id: Annotated[int, ApiPath(ge=1, le=BROWSER_ID_LIMIT - 1)],
    response: Response,
):
    """Return full owner-scoped note text for read-only viewing."""
    _require_console_member()
    try:
        raw = await execute("console_note_get", {"note_id": note_id})
        if raw.get("error") == "not_found":
            raise HTTPException(404, "Note not found.")
        if "error" in raw:
            raise StorageUnavailable()
        result = NoteDetail.model_validate(raw)
        if result.note_id != note_id:
            raise StorageUnavailable()
    except PermissionError:
        raise HTTPException(403, "Access denied.") from None
    except (StorageUnavailable, ValidationError):
        raise HTTPException(503, "Note temporarily unavailable.") from None
    response.headers["Cache-Control"] = "private, no-store"
    return result
