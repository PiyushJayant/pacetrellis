"""Shared validation for API bodies, identifiers and idempotent requests."""

from typing import Annotated
from uuid import UUID

from fastapi import Header
from pydantic import BaseModel, ConfigDict, Field

OperationKey = Annotated[UUID, Header(alias="Idempotency-Key")]
PositiveId = Annotated[int, Field(strict=True, gt=0, lt=2**63)]
# JavaScript clients must be able to round-trip identifiers exactly.
BrowserId = Annotated[int, Field(strict=True, gt=0, lt=2**53)]


class ApiModel(BaseModel):
    """Reject undeclared fields on API payloads."""

    model_config = ConfigDict(extra="forbid")
