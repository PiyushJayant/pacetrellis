"""Authenticated, confirmation-gated privacy request API."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException, Request, status

from pacetrellis.api_types import ApiModel
from pacetrellis.config import settings
from pacetrellis.identity import RequestIdentity, require_identity
from pacetrellis.privacy import (
    PrivacyConflictError,
    PrivacyUnavailableError,
    privacy_store,
)

router = APIRouter(prefix="/api/privacy/erasure-requests", tags=["privacy"])


class ErasureRequest(ApiModel):
    subject_id: uuid.UUID | None = None
    confirmation: str


def _identity(request: Request) -> RequestIdentity:
    if settings.auth_mode != "identity_platform":
        raise HTTPException(403, "Privacy requests require authenticated identity mode.")
    identity = getattr(request.state, "identity", None)
    if identity is None:
        try:
            identity = require_identity()
        except RuntimeError:
            raise HTTPException(
                403, "Privacy requests require authenticated identity mode."
            ) from None
    return identity


def _translate(operation, **parameters):
    try:
        return operation(**parameters)
    except PrivacyConflictError as error:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The erasure request conflicts with tenant policy.",
        ) from error
    except PrivacyUnavailableError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Privacy request processing is temporarily unavailable.",
            headers={"Retry-After": "5"},
        ) from error


@router.post("", status_code=status.HTTP_202_ACCEPTED)
def request_erasure(payload: ErasureRequest, request: Request):
    identity = _identity(request)
    if payload.confirmation != "ERASE_SUBJECT_DATA":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Set confirmation to ERASE_SUBJECT_DATA to submit this request.",
        )
    target = payload.subject_id or identity.subject_id
    if target != identity.subject_id and identity.role not in {"admin", "owner"}:
        raise HTTPException(403, "Cannot request erasure for another subject.")
    return _translate(
        privacy_store.request_erasure,
        tenant_id=identity.tenant_id,
        actor_subject_id=identity.subject_id,
        target_subject_id=target,
    )


@router.get("")
def list_erasure_requests(request: Request):
    identity = _identity(request)
    return {
        "requests": _translate(
            privacy_store.list_erasure_requests,
            tenant_id=identity.tenant_id,
            actor_subject_id=identity.subject_id,
        )
    }
