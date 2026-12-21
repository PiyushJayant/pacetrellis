"""Opt-in task and calendar subscriptions, independent of chat and model calls."""

from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator

from productivity_intelligence.config import settings
from productivity_intelligence.identity import require_identity
from productivity_intelligence.runtime_store import StorageUnavailable, execute

router = APIRouter(prefix="/api/watches", tags=["watches"])
Source = Literal["task", "calendar"]
Clock = Annotated[str, Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]


class Subscription(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation: Literal["SUBSCRIBE"]
    timezone: str = Field(min_length=1, max_length=80)
    muted: StrictBool = False
    quiet_start: Clock | None = None
    quiet_end: Clock | None = None

    @field_validator("timezone")
    @classmethod
    def known_zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("Provide a valid IANA timezone.") from None
        return value

    @model_validator(mode="after")
    def valid_hours(self):
        if (self.quiet_start is None) != (self.quiet_end is None) or (
            self.quiet_start is not None and self.quiet_start == self.quiet_end
        ):
            raise ValueError("Set two different quiet-hour boundaries or omit both.")
        return self


class WatchSettings(BaseModel):
    source: Source
    timezone: str
    muted: StrictBool
    quiet_start: Clock | None
    quiet_end: Clock | None


class SettingsResult(BaseModel):
    subscriptions: list[WatchSettings]


class Notification(BaseModel):
    event_id: int
    entity_id: int
    kind: Literal["task_completed", "event_scheduled", "event_deleted"]
    source: Source
    received_at: str
    delivered_at: str


class Inbox(BaseModel):
    notifications: list[Notification]


async def _run(operation: str, args: dict):
    if settings.auth_mode != "identity_platform" or settings.app_mode != "full":
        raise HTTPException(403, "Authenticated full mode required.")
    try:
        identity = require_identity()
    except RuntimeError:
        raise HTTPException(403, "Authentication required.") from None
    if identity.role not in {"owner", "admin", "member"}:
        raise HTTPException(403, "Membership cannot manage watches.")
    try:
        result = await execute(operation, args)
    except PermissionError:
        raise HTTPException(403, "Watch access denied.") from None
    except StorageUnavailable:
        raise HTTPException(
            503, "Watch storage unavailable.", headers={"Retry-After": "5"}
        ) from None
    if result.get("error") == "invalid":
        raise HTTPException(422, "Invalid watch settings.")
    if "error" in result:
        raise HTTPException(503, "Watch storage unavailable.")
    return result


@router.get("", response_model=SettingsResult)
async def subscriptions():
    return await _run("watch_list", {})


@router.put("/{source}", response_model=SettingsResult)
async def configure(source: Source, settings: Subscription):
    return await _run("watch_put", {"source": source, **settings.model_dump()})


@router.delete("/{source}", response_model=SettingsResult)
async def unsubscribe(source: Source):
    return await _run("watch_delete", {"source": source})


@router.get("/inbox", response_model=Inbox)
async def inbox():
    return await _run("watch_inbox", {})
