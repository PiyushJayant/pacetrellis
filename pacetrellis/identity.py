"""Verified request identity and tenant context.

Identity Platform ID tokens are verified at the HTTP boundary. Downstream tools
read only this ContextVar; tenant identifiers are never model-controlled tool
arguments.
"""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import Any, Iterator, Mapping

import google.auth.transport.requests
from fastapi import Request
from fastapi.responses import JSONResponse
from google.auth.exceptions import GoogleAuthError
from google.oauth2 import id_token
from starlette.concurrency import run_in_threadpool

from pacetrellis.api_types import RequestTooLargeError, read_bounded_body
from pacetrellis.config import settings
from pacetrellis.identity_provider import BINDING, provider
from pacetrellis.membership import (
    VALID_ROLES,
    MembershipDeniedError,
    MembershipUnavailableError,
    membership_store,
)
from pacetrellis.tokenization import subject_token, tenant_token

LOGGER = logging.getLogger(__name__)
SUBJECT_NAMESPACE = uuid.UUID("2ea7b872-6bc4-4a37-9a58-75fd18d94086")
_ADK_APP = "pacetrellis"
_ADK_ALIASES = {
    "appName": "app_name",
    "userId": "user_id",
    "sessionId": "session_id",
    "newMessage": "new_message",
    "stateDelta": "state_delta",
    "functionCallEventId": "function_call_event_id",
    "invocationId": "invocation_id",
}


@dataclass(frozen=True)
class RequestIdentity:
    """Server-trusted identity propagated for one request."""

    tenant_id: uuid.UUID
    subject_id: uuid.UUID
    external_subject: str
    issuer: str
    role: str
    # Chat write controls are request metadata, never identity claims or model inputs.
    creation_key: uuid.UUID | None = field(default=None, compare=False, repr=False)
    creation_namespace: uuid.UUID | None = field(default=None, compare=False, repr=False)
    claimed_role: str = field(default="", repr=False)
    claim_id: uuid.UUID | None = field(default=None, repr=False)
    authenticated_at: int = field(default=0, repr=False)


_current_identity: ContextVar[RequestIdentity | None] = ContextVar(
    "request_identity", default=None
)


def derive_subject_id(issuer: str, external_subject: str) -> uuid.UUID:
    """Return a stable, non-reversible internal identifier for an IdP subject."""

    return uuid.uuid5(SUBJECT_NAMESPACE, f"{issuer}\x1f{external_subject}")


def _uuid_claim(value: Any, claim_name: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError) as error:
        raise ValueError(f"{claim_name} must be a UUID") from error


@dataclass(frozen=True, repr=False)
class Principal:
    """A provider identity, not yet authorized for any application operation."""

    issuer: str
    uid: str
    authenticated_at: int
    claims: dict[str, Any]

    @property
    def subject_id(self) -> uuid.UUID:
        return derive_subject_id(self.issuer, self.uid)

    def identity(self) -> RequestIdentity:
        tenant = self.claims.get(settings.identity_tenant_claim)
        role = self.claims.get(settings.identity_role_claim)
        if tenant is None:
            raise ValueError("identity tenant claim is missing")
        if not isinstance(role, str) or role not in VALID_ROLES:
            raise ValueError("invalid role claim")
        return RequestIdentity(
            tenant_id=_uuid_claim(tenant, settings.identity_tenant_claim),
            subject_id=self.subject_id, external_subject=self.uid, issuer=self.issuer,
            role="member", claimed_role=role, authenticated_at=self.authenticated_at,
            claim_id=_uuid_claim(self.claims[BINDING], BINDING)
            if self.claims.get(BINDING) is not None else None,
        )


class IdentityTokenVerifier:
    """Verify Firebase/Identity Platform JWTs using Google's rotating keys."""

    def __init__(self) -> None:
        self._request = google.auth.transport.requests.Request()

    def verify(self, token: str) -> RequestIdentity:
        return self.principal(token).identity()

    def principal(self, token: str, *, accepting: bool = False) -> Principal:
        claims = id_token.verify_firebase_token(
            token,
            self._request,
            audience=settings.identity_platform_project_id,
            clock_skew_in_seconds=settings.auth_clock_skew_seconds,
        )
        expected_issuer = (
            f"https://securetoken.google.com/{settings.identity_platform_project_id}"
        )
        if claims.get("iss") != expected_issuer:
            raise ValueError("token issuer is invalid")
        external_subject = claims.get("sub")
        if (
            not isinstance(external_subject, str)
            or not external_subject
            or len(external_subject) > 128
        ):
            raise ValueError("token subject is invalid")

        firebase_claim = claims.get("firebase", {})
        if not isinstance(firebase_claim, Mapping) or (
            firebase_claim.get("tenant", "") != settings.identity_platform_tenant_id
        ):
            raise ValueError("token belongs to an unauthorized Identity Platform tenant")
        if not accepting and claims.get(settings.identity_tenant_claim) is None:
            raise ValueError("identity tenant claim is missing")
        instant = claims.get("auth_time")
        latest = time.time() + settings.auth_clock_skew_seconds
        if type(instant) is not int or not 0 < instant <= latest:
            raise ValueError("invalid authentication time")
        # A valid signature can outlive a disabled account, an explicit provider
        # revocation or a change in provider-side tenant assignment.
        attributes = provider.account(external_subject, instant)
        for name in (settings.identity_tenant_claim, settings.identity_role_claim, BINDING):
            if claims.get(name) != attributes.get(name):
                raise ValueError("stale provider claim")
        return Principal(expected_issuer, external_subject, instant, attributes)


_verifier = IdentityTokenVerifier()


def authorize(identity: RequestIdentity) -> str:
    return membership_store.authorize(
        tenant_id=identity.tenant_id, subject_id=identity.subject_id, issuer=identity.issuer,
        external_subject=identity.external_subject, claimed_role=identity.claimed_role,
        claim_id=identity.claim_id, authenticated_at=identity.authenticated_at,
    )


def require_identity() -> RequestIdentity:
    identity = _current_identity.get()
    if identity is None:
        raise RuntimeError("No verified request identity is available")
    return identity


def current_tenant_id() -> str:
    return str(require_identity().tenant_id)


def current_subject_id() -> str:
    return str(require_identity().subject_id)


def current_subject_token() -> str:
    """Return a tenant-scoped, keyed analytics subject token."""

    identity = require_identity()
    return subject_token(
        settings.pseudonymization_key,
        identity.tenant_id,
        identity.subject_id,
    )


def current_tenant_token() -> str:
    """Return a keyed tenant token without exposing the operational UUID."""

    return tenant_token(settings.pseudonymization_key, require_identity().tenant_id)


@contextmanager
def identity_scope(identity: RequestIdentity) -> Iterator[None]:
    """Install identity for tests and trusted non-HTTP orchestration."""

    token = _current_identity.set(identity)
    try:
        yield
    finally:
        _current_identity.reset(token)


def _demo_identity() -> RequestIdentity:
    return RequestIdentity(
        tenant_id=settings.default_tenant_id,
        subject_id=settings.demo_subject_id,
        external_subject="local-demo",
        issuer="urn:pacetrellis:local-demo",
        role="owner",
    )


def _unauthorized() -> JSONResponse:
    return JSONResponse(
        {"error": "unauthorized", "message": "A valid sign-in token is required."},
        status_code=401,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _forbidden(message: str) -> JSONResponse:
    return JSONResponse(
        {"error": "forbidden", "message": message},
        status_code=403,
    )


def _membership_unavailable() -> JSONResponse:
    return JSONResponse(
        {
            "error": "service_unavailable",
            "message": "Tenant authorization is temporarily unavailable.",
        },
        status_code=503,
        headers={"Retry-After": "5"},
    )


def _adk_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject ambiguous JSON before ADK can resolve aliases differently."""
    fields: dict[str, Any] = {}
    for key, value in pairs:
        key = _ADK_ALIASES.get(key, key)
        if key in fields:
            raise ValueError("duplicate ADK field")
        fields[key] = value
    return fields


def _is_user_message(message: Any) -> bool:
    if not isinstance(message, dict) or message.get("role") not in (None, "user"):
        return False
    parts = message.get("parts")
    if not isinstance(parts, list) or not parts:
        return False
    # A user may submit data. Function calls, responses, thoughts and execution
    # results must originate inside the runner, even in a mixed multipart turn.
    data_fields = {"text", "inlineData", "inline_data", "fileData", "file_data"}
    allowed = data_fields | {
        "id",
        "videoMetadata",
        "video_metadata",
        "mediaResolution",
        "media_resolution",
    }
    for part in parts:
        if not isinstance(part, dict):
            return False
        supplied = {key for key, value in part.items() if value is not None}
        if not supplied <= allowed or not supplied.intersection(data_fields):
            return False
    return True


async def _adk_input_allowed(request: Request, identity: RequestIdentity) -> bool:
    """Protect ADK's public chat contract without allowing client-authored history."""
    path = request.scope["path"]
    if path.startswith("/apps/") and path.split("/", 3)[2] != _ADK_APP:
        return False
    user_match = re.search(r"/users/([^/]+)(?:/|$)", path)
    if user_match and user_match.group(1) != str(identity.subject_id):
        return False

    session = re.fullmatch(r"/apps/[^/]+/users/[^/]+/sessions(?:/([^/]+))?", path)
    if session and session[1] and not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", session[1]):
        return False
    if request.method == "PATCH" and (session or (user_match and path.endswith("/memory"))):
        return False
    run = path in {"/run", "/run_sse"} and request.method == "POST"
    if not run and not (session and request.method == "POST"):
        return True
    body = await read_bounded_body(request, 1_048_576)
    request._body = body
    if session and not body:
        return True
    try:
        payload = json.loads(body, object_pairs_hook=_adk_fields)
    except (ValueError, RecursionError):
        return False
    if isinstance(payload, dict) and payload.get("session_id") is not None:
        sid = payload["session_id"]
        if not isinstance(sid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", sid):
            return False
    if session:
        # The legacy POST ending in a session ID treats the entire body as state.
        if payload is None or payload == {}:
            return True
        return (
            session.group(1) is None
            and isinstance(payload, dict)
            and payload.keys() <= {"session_id", "state", "events"}
            and payload.get("state") in (None, {})
            and payload.get("events") in (None, [])
        )
    if not isinstance(payload, dict):
        return False
    return (
        payload.get("user_id") == str(identity.subject_id)
        and payload.get("app_name") == _ADK_APP
        and payload.get("state_delta") in (None, {})
        and all(
            payload.get(key) is None
            for key in ("events", "state", "invocation_id", "function_call_event_id")
        )
        and _is_user_message(payload.get("new_message"))
    )


async def identity_middleware(request: Request, call_next):
    """Authenticate protected routes and install their trusted tenant context."""

    if request.method == "GET" and request.scope["path"] in {"/health", "/healthz", "/readyz"}:
        return await call_next(request)
    if (
        settings.auth_mode == "identity_platform" and settings.app_mode == "full"
        and request.method == "POST"
        and request.scope["path"] in {"/auth/sign-in", "/auth/refresh"}
    ):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response
    # Only these static assets can load before sign-in. The data API always
    # goes through token validation, active membership and the SQL scope check.
    if (
        settings.auth_mode == "identity_platform" and settings.app_mode == "full"
        and request.method == "GET"
        and request.scope["path"] in {
            "/console", "/console/console.css", "/console/console.js",
            "/console/favicon.svg", "/favicon.ico",
        }
    ):
        return await call_next(request)

    if settings.auth_mode == "disabled":
        identity = _demo_identity()
    else:
        authorizations = request.headers.getlist("authorization")
        if len(authorizations) != 1:
            return _unauthorized()
        scheme, _, credential = authorizations[0].partition(" ")
        valid_token = re.fullmatch(r"[A-Za-z0-9._~+/=-]{1,8192}", credential)
        if scheme.lower() != "bearer" or not valid_token:
            return _unauthorized()
        # Avoid interpreting different identities or receipts at proxy and app boundaries.
        keys = request.headers.getlist("idempotency-key")
        if len(keys) > 1 or (keys and "," in keys[0]):
            return JSONResponse({"detail": "Ambiguous operation key"}, status_code=400)
        chat = request.scope["path"] in {"/run", "/run_sse"}
        creation_key = None
        if chat and keys:
            try:
                creation_key = uuid.UUID(keys[0])
                if str(creation_key) != keys[0].lower():
                    raise ValueError
            except ValueError:
                return JSONResponse({"detail": "Expected a UUID operation key"}, status_code=400)
        try:
            identity = await run_in_threadpool(_verifier.verify, credential)
        except MembershipUnavailableError:
            return _membership_unavailable()
        except (GoogleAuthError, ValueError, TypeError):
            # Never expose token contents or verification internals.
            LOGGER.info(
                "Rejected invalid Identity Platform token",
                extra={"security_event": "authentication_failed"},
            )
            return _unauthorized()
        try:
            authoritative_role = await run_in_threadpool(authorize, identity)
            identity = replace(
                identity, role=authoritative_role, creation_key=creation_key,
                creation_namespace=uuid.uuid4() if chat else None,
            )
        except MembershipDeniedError:
            LOGGER.info(
                "Rejected inactive tenant membership",
                extra={"security_event": "membership_denied"},
            )
            return _forbidden("No active membership exists for this tenant.")
        except MembershipUnavailableError:
            LOGGER.warning(
                "Membership verification dependency unavailable",
                extra={"security_event": "membership_verification_failed"},
            )
            return _membership_unavailable()

    context_token = _current_identity.set(identity)
    try:
        request.state.identity = identity
        if settings.auth_mode == "identity_platform":
            try:
                allowed = await _adk_input_allowed(request, identity)
            except RequestTooLargeError:
                return JSONResponse({"detail": "Request too large."}, status_code=413)
            if not allowed:
                return _forbidden(
                    "The requested application, user scope or input is not authorized."
                )
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response
    finally:
        _current_identity.reset(context_token)
