"""Side-effect-free setting parsers for the assistant, setup tools and jobs."""

from __future__ import annotations

import re
from collections.abc import Mapping
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def boolean(name: str, value: str) -> bool:
    if value not in {"true", "false"}:
        raise ValueError(f"{name} must be true or false")
    return value == "true"


def identity_claim_names(env: Mapping[str, str]) -> tuple[str, str]:
    """Use the same wire names during preflight, owner bootstrap and authentication."""
    tenant, role = env.get("IDENTITY_TENANT_CLAIM", ""), env.get("IDENTITY_ROLE_CLAIM", "")
    if not all(key and key == key.strip() for key in (tenant, role)):
        raise ValueError("IDENTITY_TENANT_CLAIM and IDENTITY_ROLE_CLAIM must be unpadded names")
    if tenant == role or {tenant, role} & {
        "app_membership_id", "iss", "sub", "aud", "iat", "exp", "auth_time", "firebase",
    }:
        raise ValueError("Identity claim names must be distinct and non-reserved")
    return tenant, role


MODEL_RATES = ("MODEL_INPUT_USD_PER_MILLION", "MODEL_OUTPUT_USD_PER_MILLION")


def model_pricing(
    env: Mapping[str, str],
) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
    """Read per-million input and output rates and an optional per-turn limit."""
    def amount(name: str) -> Decimal | None:
        value = env.get(name, "").strip()
        if not value:
            return None
        if not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,9})?", value) or Decimal(value) <= 0:
            raise ValueError(f"{name} must be a positive decimal with up to nine places")
        return Decimal(value)

    input_rate, output_rate = map(amount, MODEL_RATES)
    cost = amount("AGENT_MAX_COST_USD")
    if any((cost, input_rate, output_rate)) and not (input_rate and output_rate):
        raise ValueError("Set MODEL_INPUT_USD_PER_MILLION and MODEL_OUTPUT_USD_PER_MILLION")
    return input_rate, output_rate, cost


def note_embedding_spec(model: str, dimensions: str) -> int:
    """AlloyDB text_embedding uses the multimodal endpoint's native vector width."""
    if model != "gemini-embedding-2":
        raise ValueError("EMBEDDING_MODEL must be gemini-embedding-2 for note search")
    if dimensions != "3072":
        raise ValueError("EMBEDDING_DIMENSIONS must be 3072 for gemini-embedding-2")
    return int(dimensions)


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
