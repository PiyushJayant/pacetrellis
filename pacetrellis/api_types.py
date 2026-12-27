"""Shared validation for API bodies, identifiers and idempotent requests."""

from typing import Annotated
from uuid import UUID

from fastapi import Header, Request
from pydantic import BaseModel, ConfigDict, Field

from pacetrellis.guardrails import BROWSER_ID_LIMIT

OperationKey = Annotated[UUID, Header(alias="Idempotency-Key")]
PositiveId = Annotated[int, Field(strict=True, gt=0, lt=2**63)]
# JavaScript clients must be able to round-trip identifiers exactly.
BrowserId = Annotated[int, Field(strict=True, gt=0, lt=BROWSER_ID_LIMIT)]


class RequestTooLargeError(ValueError):
    """Raised when a streaming HTTP request body exceeds its configured byte limit."""


async def read_bounded_body(request: Request, limit: int) -> bytes:
    """Read an HTTP request body while enforcing a hard byte ceiling."""
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise RequestTooLargeError("Request too large.")
        body.extend(chunk)
    return bytes(body)


class ApiModel(BaseModel):
    """Reject undeclared fields on API payloads."""

    model_config = ConfigDict(extra="forbid")
