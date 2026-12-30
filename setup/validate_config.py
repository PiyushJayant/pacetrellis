"""Check deployment values against runtime contracts without loading a deployment file."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pacetrellis.config_values import (
    boolean,
    identity_claim_names,
    model_pricing,
    model_temperature,
    note_embedding_spec,
    pseudonymization_key,
    timezone_name,
)
from pacetrellis.resilience import validate_retry_config
from pacetrellis.resource_names import validate_inventory
from setup.cloud_guard import validate_staging_profile
from setup.env_values import bounded_integer, identity_settings, probe_max_read_latency_ms
from setup.monitoring_contract import from_environment


def resource_labels(environment: str, configured: str) -> str:
    """Bind exactly one environment label, even when the operator supplies extra labels."""
    if not re.fullmatch(r"[a-z0-9_-]{1,63}", environment):
        raise ValueError("ENVIRONMENT must be a valid label value")
    labels: dict[str, str] = {}
    for pair in configured.split(","):
        name, separator, value = pair.partition("=")
        if (
            not separator or not re.fullmatch(r"[a-z][a-z0-9_-]{0,62}", name)
            or not re.fullmatch(r"[a-z0-9_-]{0,63}", value) or name in labels
        ):
            raise ValueError("RESOURCE_LABELS must contain distinct key=value labels")
        labels[name] = value
    if labels.setdefault("environment", environment) != environment:
        raise ValueError("RESOURCE_LABELS environment must match ENVIRONMENT")
    return ",".join(f"{key}={value}" for key, value in labels.items())


def validate() -> str:
    validate_inventory(os.environ)
    validate_staging_profile(os.environ)
    if os.environ["AUTH_MODE"] == "identity_platform":
        identity_settings()
    else:
        identity_claim_names(os.environ)
    probe_max_read_latency_ms()
    from_environment()
    boolean("ENABLE_CONTEXT_EMBEDDINGS", os.getenv("ENABLE_CONTEXT_EMBEDDINGS", "false"))
    note_embedding_spec(os.environ["EMBEDDING_MODEL"], os.environ["EMBEDDING_DIMENSIONS"])
    model_pricing(os.environ)
    model_temperature(os.environ["MODEL_TEMPERATURE"])
    for name in (
        "ROUTER_THINKING_BUDGET", "SPECIALIST_THINKING_BUDGET", "ANALYTICS_THINKING_BUDGET",
        "AUTH_CLOCK_SKEW_SECONDS",
    ):
        bounded_integer(name, 0, 1_000_000)
    attempts = bounded_integer("ANALYTICS_RETRY_ATTEMPTS", 1, 100)
    try:
        validate_retry_config(
            attempts,
            float(os.environ["ANALYTICS_RETRY_BASE_SECONDS"]),
            float(os.environ["ANALYTICS_RETRY_MAX_SECONDS"]),
        )
    except ValueError as exc:
        raise ValueError(
            "ANALYTICS_RETRY_BASE_SECONDS and ANALYTICS_RETRY_MAX_SECONDS must be finite "
            "and satisfy 0 <= base <= max"
        ) from exc
    bounded_integer("PRIVACY_RETENTION_DAYS", 1, 3650)
    pseudonymization_key(os.environ["PSEUDONYMIZATION_KEY"])
    for name in ("DEFAULT_TIMEZONE", "LIFECYCLE_TIMEZONE", "PRIVACY_TIMEZONE"):
        timezone_name(name, os.environ[name])
    return resource_labels(os.environ["ENVIRONMENT"], os.environ["RESOURCE_LABELS"])


if __name__ == "__main__":
    try:
        sys.stdout.buffer.write(validate().encode("ascii"))
    except (KeyError, ValueError) as exc:
        sys.exit(f"Invalid deployment configuration: {exc}")
