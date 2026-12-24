"""Side-effect-free setting parsers for the assistant, setup tools and jobs."""

from __future__ import annotations

import re
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def boolean(name: str, value: str) -> bool:
    if value not in {"true", "false"}:
        raise ValueError(f"{name} must be true or false")
    return value == "true"


def model_temperature(value: str) -> float:
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value) or Decimal(value) > 2:
        raise ValueError("MODEL_TEMPERATURE must be a plain decimal between 0 and 2")
    return float(value)


def timezone_name(name: str, value: str) -> str:
    try:
        ZoneInfo(value)
    except (ValueError, ZoneInfoNotFoundError) as error:
        raise ValueError(f"{name} must be a valid IANA timezone") from error
    return value


def pseudonymization_key(value: str) -> str:
    """Keep the same key bytes across the assistant, privacy export and reconciliation."""
    if len(value) < 32 or value != value.strip():
        raise ValueError("PSEUDONYMIZATION_KEY requires 32 characters without edge whitespace")
    lowered = value.lower()
    if "change-me" in lowered or lowered.startswith(("replace-", "your-")):
        raise ValueError("PSEUDONYMIZATION_KEY is still a placeholder")
    return value
