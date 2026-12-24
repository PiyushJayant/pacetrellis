"""Check deployment values against runtime contracts without loading a deployment file."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from productivity_intelligence.config_values import (
    boolean,
    identity_claim_names,
    model_pricing,
    model_temperature,
    note_embedding_spec,
    pseudonymization_key,
    timezone_name,
)
from productivity_intelligence.resource_names import validate_inventory
from setup.cloud_guard import validate_staging_profile
from setup.env_values import identity_settings, probe_max_read_latency_ms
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
    pseudonymization_key(os.environ["PSEUDONYMIZATION_KEY"])
    for name in ("DEFAULT_TIMEZONE", "LIFECYCLE_TIMEZONE", "PRIVACY_TIMEZONE"):
        timezone_name(name, os.environ[name])
    return resource_labels(os.environ["ENVIRONMENT"], os.environ["RESOURCE_LABELS"])


if __name__ == "__main__":
    try:
        sys.stdout.buffer.write(validate().encode("ascii"))
    except (KeyError, ValueError) as exc:
        sys.exit(f"Invalid deployment configuration: {exc}")
