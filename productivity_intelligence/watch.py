"""Subscription rules and watch projections for task and calendar activity."""

from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, StrictBool, computed_field, field_validator, model_validator

from productivity_intelligence.api_types import ApiModel, BrowserId

Source = Literal["task", "calendar"]
Clock = Annotated[str, Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]


class Subscription(ApiModel):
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
    activity_event_id: BrowserId = Field(validation_alias="event_id")
    entity_id: BrowserId
    kind: Literal["task_completed", "event_scheduled", "event_deleted"]
    source: Source
    received_at: str
    delivered_at: str

    @computed_field
    def event_id(self) -> BrowserId:
        """Retain the previous wire field while clients adopt activity_event_id."""
        return self.activity_event_id


class NotificationInbox(BaseModel):
    notifications: list[Notification]
