"""Typed, explicit personal preferences. No free-form memory or model writes."""

import re
from datetime import date
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from productivity_intelligence.config import settings
from productivity_intelligence.identity import require_identity
from productivity_intelligence.runtime_store import StorageUnavailable, execute

router = APIRouter(prefix="/api/memories", tags=["memory"])
Topic = Literal["timezone", "language", "time_format", "work_hours"]
Version = Annotated[int, Field(ge=1, le=2**63 - 1, strict=True)]
_TIME = r"(?:[01][0-9]|2[0-3]):[0-5][0-9]"
_TOPICS = {
    "timezone": r"\b(?:time ?zone|local time|deadline|schedule|calendar)\b",
    "language": r"\b(?:language|locale|translate|translation)\b",
    "time_format": r"\b(?:time format|clock|12h|24h|12-hour|24-hour)\b",
    "work_hours": r"\b(?:work(?:ing)? hours|availability|meeting|schedule|calendar)\b",
}


def _allowed(topic: str, value: str) -> bool:
    if topic == "timezone" and re.fullmatch(r"UTC|[A-Za-z_]+/[A-Za-z_0-9+/-]+", value):
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError):
            return False
        return True
    if topic == "language":
        return value in {"en", "hi", "es", "fr", "de", "ja", "pt"}
    if topic == "time_format":
        return value in {"12h", "24h"}
    if topic == "work_hours":
        return bool(re.fullmatch(f"{_TIME}-{_TIME}", value)) and value[:5] < value[6:]
    return False


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SaveMemory(_Strict):
    value: str = Field(min_length=1, max_length=64)
    version: int = Field(ge=0, le=2**63 - 1, strict=True)
    confirmation: Literal["SAVE_MEMORY", "RECORD_OBSERVATION"]
    ttl_days: int = Field(default=30, ge=1, le=90, strict=True)


class ForgetMemory(_Strict):
    version: Version
    confirmation: Literal["FORGET_MEMORY"]


class _Memory(_Strict):
    topic: Topic
    value: str = Field(min_length=1, max_length=64)
    version: Version
    kind: Literal["fact", "preference", "observation", "inference"]
    source: Literal["user_confirmed", "user_observations"]
    evidence_days: list[date] = Field(max_length=3)
    updated_at: AwareDatetime
    expires_at: AwareDatetime


class _Records(_Strict):
    memories: list[_Memory] = Field(max_length=4)


def validate_records(result: dict) -> list[_Memory]:
    """Revalidate data from storage before passing it into the model context."""
    try:
        rows = _Records.model_validate(result).memories
        if len({row.topic for row in rows}) != len(rows) or any(
            not _allowed(row.topic, row.value) for row in rows
        ):
            raise ValueError
        return rows
    except (ValidationError, ValueError):
        raise StorageUnavailable("Invalid memory records.") from None


def relevant_topics(query: str) -> list[str]:
    # Only allowlisted keys cross the transport, never the prompt or a raw query.
    text = query[:1024].lower().replace("_", " ")
    return [key for key, pattern in _TOPICS.items() if re.search(pattern, text)]


async def _command(op: str, payload: dict) -> dict:
    if settings.auth_mode != "identity_platform":
        raise HTTPException(403, "Authentication required.")
    try:
        role = require_identity().role
    except RuntimeError:
        raise HTTPException(403, "Authentication required.") from None
    if role not in {"member", "admin", "owner"}:
        raise HTTPException(403, "Memory access denied.")
    try:
        result = await execute(op, payload)
        if "error" in result:
            code = result["error"]
            if code in ("conflict", "invalid"):
                raise HTTPException(409 if code == "conflict" else 422, code)
            raise StorageUnavailable()
        if op == "memory_delete":
            if result.get("deleted") is not True:
                raise StorageUnavailable()
            return {"deleted": True}
        rows = validate_records(result)
        if op == "memory_save" and (len(rows) != 1 or rows[0].topic != payload["topic"]):
            raise StorageUnavailable()
        return {"memories": [row.model_dump(mode="json") for row in rows]}
    except PermissionError:
        raise HTTPException(403, "Memory access denied.") from None
    except StorageUnavailable:
        raise HTTPException(503, "Memory unavailable.", headers={"Retry-After": "5"}) from None


@router.get("")
async def export_memories():
    return await _command("memory_export", {})


@router.put("/{topic}")
async def save_memory(topic: Topic, data: SaveMemory):
    if not _allowed(topic, data.value):
        raise HTTPException(422, "Unsupported preference value.")
    return await _command("memory_save", {"topic": topic, **data.model_dump()})


@router.delete("/{topic}")
async def forget_memory(topic: Topic, data: ForgetMemory):
    return await _command("memory_delete", {"topic": topic, **data.model_dump()})
