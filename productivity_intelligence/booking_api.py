"""Offer exact owner-scoped calendar slots. Only authenticated HTTP decisions can book."""

from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Header, HTTPException, Path, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from productivity_intelligence.config import settings
from productivity_intelligence.identity import (
    current_subject_token,
    current_tenant_token,
    require_identity,
)
from productivity_intelligence.learning_api import PositiveID, StudyRequest, learning_plan
from productivity_intelligence.runtime_store import StorageUnavailable, execute

router = APIRouter(prefix="/api/bookings", tags=["bookings"])
Key = Annotated[UUID, Header(alias="Idempotency-Key")]
BrowserID = Annotated[int, Field(strict=True, gt=0, lt=2**53)]
Title = Annotated[str, Field(min_length=1, max_length=180)]
Minutes = Annotated[int, Field(strict=True, ge=1, le=1440)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _ChatEvent(_Strict):
    title: Title
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    time: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    duration_minutes: Minutes = 60
    description: str = Field(default="", max_length=1000)


class _Study(_Strict):
    goal_id: UUID
    version: PositiveID
    task_id: PositiveID


class StudySlot(StudyRequest):
    version: PositiveID
    task_id: PositiveID
    title: Title
    start: AwareDatetime
    timezone: str = Field(min_length=1, max_length=64)


class _Slot(_Strict):
    title: Title
    description: str = Field(max_length=1000)
    start: AwareDatetime
    timezone: str = Field(min_length=1, max_length=64)
    duration_minutes: Minutes
    study: _Study | None = None


class _Booking(_Slot):
    booking_id: UUID
    expires_at: AwareDatetime
    state: Literal["pending", "approved", "declined"]
    event_id: BrowserID | None

    @model_validator(mode="after")
    def validate_booking(self):
        if (self.state == "approved") != (self.event_id is not None) or not self.title.strip():
            raise ValueError("Inconsistent booking")
        ZoneInfo(self.timezone)
        return self


class _Inbox(_Strict):
    bookings: list[_Booking] = Field(max_length=50)


class LegacyEvent(_Strict):
    version: BrowserID
    event_id: BrowserID
    title: str = Field(max_length=180)
    wall_time: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?$")
    duration_minutes: PositiveID


class LegacyPage(_Strict):
    events: list[LegacyEvent] = Field(max_length=20)
    next_before_id: BrowserID | None


class ResolveTime(_Strict):
    version: BrowserID
    confirmation: Literal["CONFIRM_TIMEZONE"]
    start: str = Field(
        pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:[0-5]\d)$"
    )
    timezone: str = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def check_wall(self):
        try:
            zone = ZoneInfo(self.timezone)
            candidate = datetime.fromisoformat(self.start)
            local = candidate.astimezone(zone)
        except (ZoneInfoNotFoundError, OverflowError, ValueError):
            raise ValueError("Provide a valid source zone and offset.") from None
        if local.utcoffset() != candidate.utcoffset():
            raise ValueError("The offset does not match the original wall time.")
        return self


class Book(_Strict):
    confirmation: Literal["BOOK_EVENT"]


class Decline(_Strict):
    confirmation: Literal["DECLINE"]


def _authorize() -> None:
    try:
        if (
            settings.app_mode != "full" or settings.auth_mode != "identity_platform"
            or require_identity().role not in {"member", "owner", "admin"}
        ):
            raise PermissionError
    except (PermissionError, RuntimeError):
        raise HTTPException(403, "Booking access denied.") from None


async def _command(verb: str, payload: dict) -> dict:
    _authorize()
    try:
        if verb == "approve":
            payload = {
                **payload, "tenant_token": current_tenant_token(),
                "subject_token": current_subject_token(),
            }
        result = await execute("learning_booking_" + verb, payload)
        if not isinstance(result, dict):
            raise StorageUnavailable()
        if "error" in result:
            code = {"invalid": 422, "not_found": 404, "conflict": 409, "expired": 409}.get(
                result["error"], 503
            )
            raise HTTPException(code, "Booking unavailable. Refresh the calendar and proposals.")
        if verb == "legacy":
            return LegacyPage.model_validate(result).model_dump()
        if verb == "resolve":
            if (
                result.keys() != {"resolved", "event_id"} or result["resolved"] is not True
                or type(result["event_id"]) is not int or result["event_id"] != payload["event_id"]
            ):
                raise StorageUnavailable()
            return {"resolved": True, "event_id": payload["event_id"]}
        if verb == "list":
            inbox = _Inbox.model_validate(result)
            if any(item.state != "pending" for item in inbox.bookings):
                raise StorageUnavailable()
            return inbox.model_dump(mode="json")
        row = _Booking.model_validate(result)
        if verb == "propose":
            expected = _Slot.model_validate(payload)
            if row.state != "pending" or any(
                getattr(row, name) != value for name, value in expected
            ):
                raise StorageUnavailable()
        elif (
            str(row.booking_id) != payload["booking_id"]
            or row.state != {"approve": "approved", "decline": "declined"}[verb]
        ):
            raise StorageUnavailable()
        return row.model_dump(mode="json")
    except PermissionError:
        raise HTTPException(403, "Booking access denied.") from None
    except (ValueError, OverflowError, ZoneInfoNotFoundError, StorageUnavailable):
        raise HTTPException(503, "Cannot verify booking. Check the inbox.") from None


def _chat_slot(args: dict) -> dict:
    event = _ChatEvent.model_validate(args)
    zone = ZoneInfo(settings.default_timezone)
    local = datetime.fromisoformat(f"{event.date}T{event.time}")
    first = local.replace(tzinfo=zone, fold=0)
    # Local wall times in a gap or fold have no unique instant.
    if first.utcoffset() != local.replace(tzinfo=zone, fold=1).utcoffset():
        raise ValueError("Ambiguous or nonexistent time")
    return {
        "title": event.title.strip(), "description": event.description,
        "start": first.astimezone(UTC).isoformat(), "timezone": zone.key,
        "duration_minutes": event.duration_minutes,
    }


async def propose_event(tool: Any, args: dict[str, Any], tool_context: Any) -> dict | None:
    """Never fall through to a raw calendar insert in authenticated mode."""
    if tool.name != "create_event" or settings.auth_mode == "disabled":
        return None
    try:
        row = await _command("propose", _chat_slot(args))
    except Exception:
        return {"status": "blocked", "message": "No event booked. Check time and availability."}
    return {
        "status": "approval_required", "proposal": row,
        "message": "No event booked. Review the exact time and timezone in the console inbox.",
    }


@router.get("")
async def inbox():
    return await _command("list", {})


@router.get("/legacy")
async def legacy(before_id: Annotated[int | None, Query(gt=0, lt=2**53)] = None):
    return await _command("legacy", {"before_id": before_id} if before_id else {})


@router.post("/legacy/{event_id}/resolve")
async def resolve_legacy(
    event_id: Annotated[int, Path(gt=0, lt=2**53)], body: ResolveTime,
):
    return await _command("resolve", {"event_id": event_id, **body.model_dump()})


@router.post("/study")
async def offer_study_slot(body: StudySlot):
    """Recompute the preview. A client cannot inject a different date, task or title."""
    _authorize()
    request = StudyRequest(
        goal_id=body.goal_id, minutes_per_task=body.minutes_per_task, daily_limit=body.daily_limit,
    )
    plan = await learning_plan(request)
    if (
        body.version != plan["version"] or body.timezone != plan["timezone"]
        or not any(
            slot["task_id"] == body.task_id and slot["title"] == body.title
            and datetime.fromisoformat(slot["start"]) == body.start
            for slot in plan["slots"]
        )
    ):
        raise HTTPException(409, "The study slot has changed. Preview the schedule again.")
    return await _command("propose", {
        "title": body.title, "description": "", "duration_minutes": body.minutes_per_task,
        "start": body.start.astimezone(UTC).isoformat(), "timezone": body.timezone,
        "study": {
            "goal_id": str(body.goal_id), "version": body.version, "task_id": body.task_id,
        },
    })


@router.post("/{booking_id}/approve")
async def approve(booking_id: UUID, body: Book, key: Key):
    return await _command("approve", {
        "booking_id": str(booking_id), "key": str(key), **body.model_dump(),
    })


@router.post("/{booking_id}/decline")
async def decline(booking_id: UUID, body: Decline, key: Key):
    return await _command("decline", {
        "booking_id": str(booking_id), "key": str(key), **body.model_dump(),
    })
