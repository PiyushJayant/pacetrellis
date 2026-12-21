"""Same-origin password exchange and refresh. Credentials never enter ADK."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from google.auth.exceptions import GoogleAuthError
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError
from starlette.concurrency import run_in_threadpool

from productivity_intelligence.config import settings
from productivity_intelligence.identity import Principal, _verifier, authorize
from productivity_intelligence.identity_provider import BINDING, Tokens, provider
from productivity_intelligence.membership import (
    VALID_ROLES,
    MembershipConflictError,
    MembershipDeniedError,
    MembershipUnavailableError,
    membership_store,
)

router = APIRouter(prefix="/auth", tags=["identity"])


class SignIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=1, max_length=254)
    password: SecretStr = Field(min_length=1, max_length=4096)
    invitation_id: UUID | None = None


class Refresh(BaseModel):
    model_config = ConfigDict(extra="forbid")
    refresh_token: SecretStr = Field(min_length=1, max_length=8192)


def _sync(
    principal: Principal, tokens: Tokens, tenant: UUID, role: str, binding: UUID | None,
) -> tuple[Principal, Tokens]:
    claims = principal.claims.copy()
    if claims.get(settings.identity_tenant_claim) not in (None, str(tenant)):
        raise MembershipConflictError("refusing to overwrite another tenant")
    claims[settings.identity_tenant_claim] = str(tenant)
    claims[settings.identity_role_claim] = role
    if binding is not None:
        claims[BINDING] = str(binding)
    else:
        claims.pop(BINDING, None)
    if claims != principal.claims:
        provider.set_claims(principal.uid, claims)
    refreshed = provider.refresh(tokens.refresh_token)
    verified = _verifier.principal(refreshed.id_token)
    identity = verified.identity()
    if (
        identity.subject_id != principal.subject_id or identity.tenant_id != tenant
        or identity.claimed_role != role or identity.claim_id != binding
        or identity.authenticated_at != principal.authenticated_at
    ):
        raise MembershipDeniedError("unexpected identity after refresh")
    return verified, refreshed


def _login(form: SignIn) -> tuple[Principal, Tokens]:
    tokens = provider.sign_in(form.email, form.password.get_secret_value())
    principal = _verifier.principal(tokens.id_token, accepting=form.invitation_id is not None)
    if form.invitation_id is not None:
        fields = dict(
            invitation_id=str(form.invitation_id), target=str(principal.subject_id),
            issuer=principal.issuer, external_subject=principal.uid,
        )
        plan = membership_store.invitation("prepare", **fields)
        if not plan.get("tenant_id") or plan.get("role") not in VALID_ROLES:
            raise MembershipUnavailableError("invalid invitation")
        tenant, role = UUID(plan["tenant_id"]), plan["role"]
        principal, tokens = _sync(principal, tokens, tenant, role, form.invitation_id)
        receipt = membership_store.invitation(
            "accept", **fields, tenant_id=str(tenant), role=role,
            authenticated_at=str(principal.authenticated_at),
        )
        if receipt.get("status") != "active":
            raise MembershipUnavailableError("activation unavailable")
    else:
        # Only a fresh password exchange can resynchronize a changed grant.
        # A refresh, including an old refresh token, cannot rewrite claims.
        tenant = UUID(principal.claims[settings.identity_tenant_claim])
        grant = membership_store.session_grant(
            tenant_id=tenant, subject_id=principal.subject_id, issuer=principal.issuer,
            external_subject=principal.uid,
        )
        if principal.authenticated_at < grant.valid_since:
            raise MembershipDeniedError("stale sign-in")
        if (
            principal.claims.get(settings.identity_role_claim) != grant.role
            or principal.claims.get(BINDING) != (str(grant.claim_id) if grant.claim_id else None)
        ):
            principal, tokens = _sync(principal, tokens, tenant, grant.role, grant.claim_id)
    return principal, tokens


def _exchange(form: SignIn | Refresh):
    try:
        if isinstance(form, SignIn):
            principal, tokens = _login(form)
        else:
            tokens = provider.refresh(form.refresh_token.get_secret_value())
            principal = _verifier.principal(tokens.id_token)
        identity = principal.identity()
        role = authorize(identity)
        return {
            "id_token": tokens.id_token, "refresh_token": tokens.refresh_token,
            "expires_in": tokens.expires_in, "subject_id": identity.subject_id,
            "tenant_id": identity.tenant_id, "role": role,
        }
    except MembershipConflictError:
        raise HTTPException(409, "Invitation unavailable.") from None
    except MembershipDeniedError:
        raise HTTPException(403, "Active membership required.") from None
    except MembershipUnavailableError:
        raise HTTPException(503, "Sign-in unavailable.") from None
    except (GoogleAuthError, ValueError, TypeError):
        raise HTTPException(401, "Sign-in required.") from None


async def _session(request: Request, model: type[SignIn] | type[Refresh]):
    if settings.auth_mode != "identity_platform" or not settings.identity_platform_web_api_key:
        raise HTTPException(503, "Sign-in unavailable.")
    if (
        request.headers.get("sec-fetch-site", "same-origin") != "same-origin"
        or request.headers.get("content-type", "").split(";")[0].lower() != "application/json"
        or request.url.query
    ):
        raise HTTPException(400, "Expected same-origin JSON.")
    # FastAPI's default validation errors can echo credentials. Parse bounded
    # input here and emit a fixed error even for malformed or unexpected fields.
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 16384:
            raise HTTPException(413, "Request too large.")
        body.extend(chunk)
    try:
        form = model.model_validate_json(body)
    except ValidationError:
        raise HTTPException(422, "Invalid sign-in request.") from None
    return await run_in_threadpool(_exchange, form)


@router.post("/sign-in")
async def sign_in(request: Request):
    return await _session(request, SignIn)


@router.post("/refresh")
async def refresh(request: Request):
    return await _session(request, Refresh)
