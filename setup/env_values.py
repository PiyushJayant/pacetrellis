"""Strict environment readers shared by provisioning and Cloud Run jobs."""

import json
import os
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from productivity_intelligence.config_values import boolean, identity_claim_names


def valid_owner_uid(subject: str) -> bool:
    return (
        0 < len(subject) <= 128
        and subject == subject.strip()
        and not subject.startswith("replace-")
    )


def valid_before_create_url(value: str) -> bool:
    """Check the hook locally without contacting Identity Platform."""
    try:
        hook = urlsplit(value)
        return (
            hook.scheme == "https"
            and bool(hook.hostname)
            and hook.username is None
            and hook.password is None
            and hook.port != 0
            and not hook.netloc.endswith(":")
            and "#" not in value and "\\" not in value
            and value.isprintable() and not any(c.isspace() for c in value)
        )
    except ValueError:
        return False


def probe_max_read_latency_ms(*, for_plan: bool = False) -> int:
    """Cap each authenticated read independently of percentile-based monitoring."""
    key = "PROBE_MAX_READ_LATENCY_MS"
    return validate_probe_limit(os.getenv(key, "2000" if for_plan else ""))


def validate_probe_limit(raw: str) -> int:
    if not re.fullmatch(r"[1-9][0-9]{0,3}", raw) or int(raw) > 5000:
        raise ValueError("PROBE_MAX_READ_LATENCY_MS must be 1..5000 milliseconds")
    return int(raw)


def required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ValueError(f"{name} is required")
    return value


def bounded_integer(name: str, minimum: int, maximum: int) -> int:
    try:
        value = int(required(name))
    except ValueError as error:
        raise ValueError(f"{name} must be an integer") from error
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def encode_bootstrap_claims(claims: dict[str, Any]) -> str:
    """Measure the exact customAttributes string, including JSON escaping."""
    encoded = json.dumps(claims, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    if len(encoded) > 1000:
        raise ValueError("Bootstrap account attributes exceed provider limit")
    return encoded


@dataclass(frozen=True, repr=False)
class IdentitySettings:
    project: str
    realm: str
    subject: str
    owner: dict[str, str]
    controlled_registration: bool
    before_create_url: str
    min_password_length: int
    max_password_length: int


def identity_settings(*, for_plan: bool = False) -> IdentitySettings:
    """Validate bootstrap inputs locally, before provisioning or credential lookup."""
    project = required("IDENTITY_PLATFORM_PROJECT_ID")
    realm = os.getenv("IDENTITY_PLATFORM_TENANT_ID", "")
    for name, value in (
        ("IDENTITY_PLATFORM_PROJECT_ID", project), ("IDENTITY_PLATFORM_TENANT_ID", realm),
    ):
        if value != os.getenv(name, "") or (value and not re.fullmatch(r"[\w-]+", value, re.ASCII)):
            raise ValueError(f"Invalid {name}")
    subject = os.getenv("BOOTSTRAP_IDP_SUBJECT", "")
    if not valid_owner_uid(subject):
        raise ValueError("Invalid BOOTSTRAP_IDP_SUBJECT")
    tenant_key, role_key = identity_claim_names(os.environ)
    owner = {tenant_key: str(UUID(required("DEFAULT_TENANT_ID"))), role_key: "owner"}
    encode_bootstrap_claims(owner)
    controlled = boolean(
        "ENABLE_IDENTITY_CONTROLLED_REGISTRATION",
        os.getenv("ENABLE_IDENTITY_CONTROLLED_REGISTRATION", ""),
    )
    hook = os.getenv("IDENTITY_BEFORE_CREATE_URL", "")
    if controlled and (hook or not for_plan) and not valid_before_create_url(hook):
        raise ValueError("IDENTITY_BEFORE_CREATE_URL must be an HTTPS endpoint without credentials")
    minimum = bounded_integer("IDENTITY_PASSWORD_MIN_LENGTH", 6, 30)
    maximum = bounded_integer("IDENTITY_PASSWORD_MAX_LENGTH", 6, 4096)
    if minimum > maximum:
        raise ValueError("IDENTITY_PASSWORD_MIN_LENGTH cannot exceed the maximum")
    return IdentitySettings(project, realm, subject, owner, controlled, hook, minimum, maximum)
