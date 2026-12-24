"""Strict environment readers shared by provisioning and Cloud Run jobs."""

import os
import re
from urllib.parse import urlsplit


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
            and not hook.fragment
            and not any(c.isspace() for c in value)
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
