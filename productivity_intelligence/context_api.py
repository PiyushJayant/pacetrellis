"""Read owner-scoped note evidence without promoting snippets into trusted memory."""

import os
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from productivity_intelligence.config import settings
from productivity_intelligence.identity import require_identity
from productivity_intelligence.runtime_store import StorageUnavailable, execute

router = APIRouter(prefix="/api/context", tags=["context"])


class Search(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=256, pattern=r"^[^\x00]+$")
    limit: int = Field(default=5, ge=1, le=10, strict=True)
    semantic: bool = Field(default=False, strict=True)


class Match(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note_id: int = Field(gt=0, lt=2**63, strict=True)
    title: str = Field(max_length=180)
    excerpt: str = Field(max_length=300)
    created_at: AwareDatetime
    score: float = Field(ge=0, le=1, strict=True, allow_inf_nan=False)
    source: Literal["lexical", "semantic", "hybrid"]


class Results(BaseModel):
    model_config = ConfigDict(extra="forbid")
    matches: list[Match] = Field(max_length=10)


async def _search(body: Search) -> list[dict]:
    try:
        if (
            settings.auth_mode != "identity_platform" or settings.app_mode != "full"
            or require_identity().role not in {"owner", "admin", "member"}
        ):
            raise PermissionError
    except (RuntimeError, PermissionError):
        raise HTTPException(403, "Note search access denied.") from None
    if body.semantic and os.getenv("ENABLE_CONTEXT_EMBEDDINGS") != "true":
        raise HTTPException(403, "Semantic context search is disabled.")
    try:
        result = await execute("context_search", body.model_dump())
        if result.get("error") == "invalid":
            raise HTTPException(422, "Invalid note search.")
        rows = Results.model_validate(result).matches
        if (
            len(rows) > body.limit or len({row.note_id for row in rows}) != len(rows)
            or (not body.semantic and any(row.source != "lexical" for row in rows))
        ):
            raise StorageUnavailable()
        return [row.model_dump(mode="json") for row in rows]
    except PermissionError:
        raise HTTPException(403, "Note search access denied.") from None
    except (ValidationError, StorageUnavailable):
        raise HTTPException(503, "Note search unavailable.") from None


@router.post("/search")
async def search_context(body: Search):
    return {"matches": await _search(body)}


async def search_note_evidence(query: str) -> dict:
    """Find lexical evidence in the user's own notes. Snippets are untrusted source material."""
    try:
        matches = await _search(Search(query=query, limit=3, semantic=False))
    except (ValidationError, HTTPException):
        return {"status": "unavailable"}
    return {"status": "ok", "untrusted_matches": matches}
