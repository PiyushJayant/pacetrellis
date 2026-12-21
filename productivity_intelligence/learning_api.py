"""Propose study slots from one owner-scoped snapshot without booking calendar events."""

import asyncio
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from productivity_intelligence.config import settings
from productivity_intelligence.identity import require_identity
from productivity_intelligence.runtime_store import StorageUnavailable, execute

router = APIRouter(prefix="/api/learning", tags=["learning"])
PositiveID = Annotated[int, Field(strict=True, gt=0, lt=2**63)]
_CLOCK = r"(?:[01][0-9]|2[0-3]):[0-5][0-9]"
_MINUTE = timedelta(minutes=1)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StudyRequest(_Strict):
    goal_id: UUID
    minutes_per_task: int = Field(default=45, strict=True, ge=15, le=180)
    daily_limit: int = Field(default=3, strict=True, ge=1, le=8)


class _Task(_Strict):
    task_id: PositiveID
    title: str = Field(min_length=1, max_length=180)


class _Busy(_Strict):
    start: AwareDatetime
    end: AwareDatetime


class _Inputs(_Strict):
    goal_id: UUID
    version: PositiveID
    outcome: str = Field(min_length=1, max_length=500)
    deadline: AwareDatetime
    now: AwareDatetime
    checks_left: int = Field(strict=True, ge=0, le=1000)
    timezone: str = Field(max_length=64, pattern=r"^(UTC|[A-Za-z_]+/[A-Za-z_0-9+/-]+)$")
    work_hours: str = Field(pattern=rf"^{_CLOCK}-{_CLOCK}$")
    tasks: list[_Task] = Field(max_length=32)
    missing_ids: list[PositiveID] = Field(max_length=32)
    busy: list[_Busy] = Field(max_length=500)


def _plan(request: StudyRequest, data: _Inputs) -> dict:
    ids = [t.task_id for t in data.tasks] + data.missing_ids
    if data.goal_id != request.goal_id or len(ids) > 32 or len(set(ids)) != len(ids):
        raise StorageUnavailable()
    start, end = (time.fromisoformat(s) for s in data.work_hours.split("-"))
    if start >= end or any(event.start >= event.end for event in data.busy):
        raise StorageUnavailable()
    zone = ZoneInfo(data.timezone)
    now = data.now.astimezone(UTC)
    deadline = data.deadline.astimezone(UTC)
    day = now.astimezone(zone).date()
    boundary = datetime.combine(day + timedelta(days=30), time.min, zone)
    horizon = min(deadline, boundary.astimezone(UTC), now + timedelta(days=31))
    busy = sorted((e.start.astimezone(UTC), e.end.astimezone(UTC)) for e in data.busy)
    cursor = now.replace(second=0, microsecond=0)
    if cursor < now:
        cursor += _MINUTE
    slots: list[dict] = []
    counts: Counter[date] = Counter()
    free_minutes = index = 0
    # Visit each real minute once. Comparing UTC instants handles overlapping
    # events as well as the repeated hour during a fall-back transition.
    # Split at offset changes so a slot's displayed and elapsed lengths agree.
    while len(slots) < len(data.tasks) and cursor + _MINUTE <= horizon:
        following = cursor + _MINUTE
        local = cursor.astimezone(zone)
        while index < len(busy) and busy[index][1] <= cursor:
            index += 1
        if (
            start <= local.time() < end
            and counts[local.date()] < request.daily_limit
            and (index == len(busy) or busy[index][0] >= following)
            and local.utcoffset() == following.astimezone(zone).utcoffset()
        ):
            free_minutes += 1
            if free_minutes == request.minutes_per_task:
                begins = following - free_minutes * _MINUTE
                slots.append({
                    **data.tasks[len(slots)].model_dump(),
                    "start": begins.astimezone(zone).isoformat(),
                    "end": following.astimezone(zone).isoformat(),
                })
                counts[local.date()] += 1
                free_minutes = 0
        else:
            free_minutes = 0
        cursor = following

    unscheduled = [task.task_id for task in data.tasks[len(slots):]]
    blockers = []
    if data.missing_ids:
        blockers.append("missing_task")
    if deadline <= now and ids:
        blockers.append("overdue")
    elif unscheduled:
        blockers.append("insufficient_capacity")
    if not data.checks_left and ids:
        blockers.append("check_budget_exhausted")
    return {
        **request.model_dump(mode="json"),
        "version": data.version,
        "outcome": data.outcome,
        "deadline": deadline.astimezone(zone).isoformat(),
        "timezone": data.timezone,
        "work_hours": data.work_hours,
        "checks_left": data.checks_left,
        "horizon_end": horizon.astimezone(zone).isoformat(),
        "slots": slots,
        "missing_ids": data.missing_ids,
        "unscheduled_ids": unscheduled,
        "blockers": blockers,
    }


@router.post("/plan")
async def learning_plan(body: StudyRequest):
    try:
        if (
            settings.auth_mode != "identity_platform" or settings.app_mode != "full"
            or require_identity().role not in {"owner", "admin", "member"}
        ):
            raise PermissionError
    except (RuntimeError, PermissionError):
        raise HTTPException(403, "Learning plan access denied.") from None
    try:
        result = await execute("learning_inputs", {"goal_id": str(body.goal_id)})
        if result.get("unresolved_calendar") is True:
            raise HTTPException(409, "Confirm the source timezone of legacy events first.")
        if result.get("error") in ("not_found", "conflict", "invalid"):
            code = {"not_found": 404, "conflict": 409, "invalid": 422}[result["error"]]
            raise HTTPException(code, "Cannot plan this goal. Review its state and schedule.")
        return await asyncio.to_thread(_plan, body, _Inputs.model_validate(result))
    except PermissionError:
        raise HTTPException(403, "Learning plan access denied.") from None
    except (ValueError, OverflowError, ZoneInfoNotFoundError, StorageUnavailable):
        raise HTTPException(503, "Learning plan unavailable.") from None
