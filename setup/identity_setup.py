"""Phase 1 Identity Platform configuration and bootstrap-user validation."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import google.auth
import requests
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from setup.cloud_guard import require_phase5  # noqa: E402

API = "https://identitytoolkit.googleapis.com"
BINDING = "app_membership_id"


def required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ValueError(f"{name} is required")
    return value


def boolean(name: str) -> bool:
    value = required(name).lower()
    if value not in {"true", "false"}:
        raise ValueError(f"{name} must be true or false")
    return value == "true"


def integer(name: str, minimum: int, maximum: int) -> int:
    try:
        value = int(required(name))
    except ValueError as error:
        raise ValueError(f"{name} must be an integer") from error
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def _response(response: requests.Response) -> dict[str, Any]:
    if response.status_code == 200:
        try:
            body = response.json()
            if isinstance(body, dict):
                return body
        except ValueError:
            pass
    raise RuntimeError("Identity Platform request failed")


def _account(session: AuthorizedSession, path: str, subject: str, realm: str) -> dict[str, Any]:
    users = _response(session.post(
        f"{path}/accounts:lookup", json={"localId": [subject]}, timeout=30, allow_redirects=False,
    )).get("users")
    if not isinstance(users, list) or len(users) != 1 or not isinstance(users[0], dict):
        raise RuntimeError("Expected exactly one bootstrap account")
    user = users[0]
    if (
        user.get("localId") != subject or user.get("tenantId", "") != realm
        or user.get("disabled", False) is not False
    ):
        raise RuntimeError("Bootstrap account is disabled or does not match the selected identity")
    try:
        claims = json.loads(user.get("customAttributes", "{}"))
        if isinstance(claims, dict):
            return claims
    except (TypeError, ValueError):
        pass
    raise RuntimeError("Invalid bootstrap account attributes")


def _configure_policy(
    session: AuthorizedSession, project: str, realm: str, policy: dict[str, Any],
    hook: str, sign_in: dict[str, Any],
) -> None:
    project_url = f"{API}/v2/projects/{project}/config"
    url = project_url
    body: dict[str, Any] = {"passwordPolicyConfig": policy}
    mask = ["passwordPolicyConfig"]
    if realm:
        url = f"{API}/v2/projects/{project}/tenants/{realm}"
        body.update(allowPasswordSignup=True, enableEmailLinkSignin=False)
        mask.extend(("allowPasswordSignup", "enableEmailLinkSignin"))
    else:
        body["signIn"] = sign_in
        mask.extend(("signIn.email", "signIn.allowDuplicateEmails"))
    if hook:
        # Triggers form a project-wide map. Never replace other triggers or
        # configure a shared hook implicitly during a tenant-only bootstrap.
        current = _response(session.get(project_url, timeout=30, allow_redirects=False))
        blocking = current.get("blockingFunctions", {})
        triggers = blocking.get("triggers", {}) if isinstance(blocking, dict) else None
        if not isinstance(triggers, dict):
            raise RuntimeError("Invalid project blocking functions")
        if realm:
            before = triggers.get("beforeCreate")
            if not isinstance(before, dict) or before.get("functionUri") != hook:
                raise RuntimeError("The project beforeCreate hook must match before tenant setup")
        else:
            body["blockingFunctions"] = {
                "triggers": {**triggers, "beforeCreate": {"functionUri": hook}}
            }
            mask.append("blockingFunctions.triggers")
    applied = _response(session.patch(
        url, params={"updateMask": ",".join(mask)}, json=body, timeout=30, allow_redirects=False,
    ))
    if applied.get("name") != url.removeprefix(f"{API}/v2/") or (
        realm and applied.get("disableAuth", False) is not False
    ):
        raise RuntimeError("Unverified or disabled identity configuration")


def configure(*, apply: bool) -> dict[str, object]:
    project = required("IDENTITY_PLATFORM_PROJECT_ID")
    realm = os.getenv("IDENTITY_PLATFORM_TENANT_ID", "")
    for name, value in (
        ("IDENTITY_PLATFORM_PROJECT_ID", project), ("IDENTITY_PLATFORM_TENANT_ID", realm),
    ):
        if value != os.getenv(name, "") or (value and not re.fullmatch(r"[\w-]+", value, re.ASCII)):
            raise ValueError(f"Invalid {name}")
    subject = required("BOOTSTRAP_IDP_SUBJECT")
    if subject.startswith("replace-"):
        raise ValueError("BOOTSTRAP_IDP_SUBJECT is still a placeholder")
    if subject != os.environ["BOOTSTRAP_IDP_SUBJECT"] or len(subject) > 128:
        raise ValueError("Invalid BOOTSTRAP_IDP_SUBJECT")
    tenant_key, role_key = required("IDENTITY_TENANT_CLAIM"), required("IDENTITY_ROLE_CLAIM")
    if tenant_key == role_key or {tenant_key, role_key} & {
        BINDING, "iss", "sub", "aud", "iat", "exp", "auth_time", "firebase",
    }:
        raise ValueError("Identity claim names must be distinct and non-reserved")
    owner = {tenant_key: str(UUID(required("DEFAULT_TENANT_ID"))), role_key: "owner"}
    controlled_registration = boolean("IDENTITY_CONTROLLED_REGISTRATION")
    before_create_url = os.getenv("IDENTITY_BEFORE_CREATE_URL", "").strip()
    min_password_length = integer("IDENTITY_PASSWORD_MIN_LENGTH", 6, 30)
    max_password_length = integer("IDENTITY_PASSWORD_MAX_LENGTH", 6, 4096)
    if min_password_length > max_password_length:
        raise ValueError("IDENTITY_PASSWORD_MIN_LENGTH cannot exceed the maximum")
    password_policy = {
        "enforcementState": "ENFORCE",
        "forceUpgradeOnSignin": True,
        "constraints": {
            "requireUppercase": True,
            "requireLowercase": True,
            "requireNonAlphanumeric": True,
            "requireNumeric": True,
            "minLength": min_password_length,
            "maxLength": max_password_length,
        },
    }
    sign_in = {"email": {"enabled": True, "passwordRequired": True}, "allowDuplicateEmails": False}
    desired = {
        "project": project,
        "realm": realm,
        "signIn": sign_in,
        "bootstrap_subject": subject,
        "controlled_registration": controlled_registration,
        "public_signup_disabled": False,
        "before_create_url_configured": bool(before_create_url),
        "passwordPolicyConfig": password_policy,
    }
    if not apply:
        return desired
    require_phase5(project, "identity", "full")
    if controlled_registration and not before_create_url:
        raise ValueError(
            "IDENTITY_BEFORE_CREATE_URL is required for controlled registration"
        )
    if controlled_registration:
        hook = urlsplit(before_create_url)
        if (hook.scheme != "https" or not hook.hostname or hook.username is not None
                or hook.password is not None or hook.port == 0 or hook.fragment
                or any(c.isspace() for c in hook.netloc)):
            raise ValueError("IDENTITY_BEFORE_CREATE_URL must be an HTTPS endpoint")
    # Keep the offline plan stable while using the v2 password policy wire format.
    policy = {
        "passwordPolicyEnforcementState": "ENFORCE",
        "forceUpgradeOnSignin": True,
        "passwordPolicyVersions": [{"customStrengthOptions": {
            "containsUppercaseCharacter": True,
            "containsLowercaseCharacter": True,
            "containsNonAlphanumericCharacter": True,
            "containsNumericCharacter": True,
            "minPasswordLength": min_password_length,
            "maxPasswordLength": max_password_length,
        }}],
    }
    path = f"{API}/v1/projects/{project}" + (f"/tenants/{realm}" if realm else "")
    try:
        credentials, _ = google.auth.default(
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
        with AuthorizedSession(credentials) as session:
            claims = _account(session, path, subject, realm)
            if BINDING in claims or any(k in claims and claims[k] != v for k, v in owner.items()):
                raise RuntimeError("Existing membership claims require reconciliation")
            merged = {**claims, **owner}
            encoded = json.dumps(merged, separators=(",", ":"), allow_nan=False)
            if len(encoded) > 1000:
                raise ValueError("Bootstrap account attributes exceed provider limit")
            _configure_policy(
                session, project, realm, policy,
                before_create_url if controlled_registration else "", sign_in,
            )
            if claims != merged:
                update = _response(session.post(
                    f"{path}/accounts:update",
                    json={"localId": subject, "customAttributes": encoded},
                    timeout=30, allow_redirects=False,
                ))
                if update.get("localId") != subject:
                    raise RuntimeError("Unverified bootstrap account update")
            if _account(session, path, subject, realm) != merged:
                raise RuntimeError("Bootstrap claims could not be verified")
    except (GoogleAuthError, requests.RequestException):
        raise RuntimeError("Identity Platform setup unavailable") from None
    # Configuring a hook does not prove that it denies unauthorized registrations.
    return {**desired, "validated": True, "registration_enforcement_verified": False}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    result = configure(apply=args.apply)
    result.pop("bootstrap_subject")
    print(result)


if __name__ == "__main__":
    main()
