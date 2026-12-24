"""Strict environment readers shared by provisioning and Cloud Run jobs."""

import os
import re


def probe_max_read_latency_ms(*, for_plan: bool = False) -> int:
    """Cap each authenticated read independently of percentile-based monitoring."""
    key = "PROBE_MAX_READ_LATENCY_MS"
    raw = os.getenv(key, "2000" if for_plan else "")
    if not re.fullmatch(r"[1-9][0-9]{0,3}", raw) or int(raw) > 5000:
        raise ValueError(f"{key} must be 1..5000 milliseconds")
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
