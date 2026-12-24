"""Manage a private .env without sourcing it or printing confidential values."""

from __future__ import annotations

import argparse
import os
import re
import secrets
import sys
import tempfile
from pathlib import Path
from uuid import UUID, uuid4

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from productivity_intelligence.config_values import (
    MODEL_RATES,
    boolean,
    model_pricing,
    model_temperature,
    note_embedding_spec,
    pseudonymization_key,
)
from setup.env_values import valid_before_create_url, valid_owner_uid, validate_probe_limit
from setup.validate_config import resource_labels

ROOT = Path(__file__).parents[1]
TEMPLATE = ROOT / ".env.example"
TARGET = ROOT / ".env"
# Sync must never invent default values for renamed operator settings.
# Keep the original file untouched until the operator has reviewed the transition.
RENAMED_SETTINGS = {
    "ALLOYDB_USER": "APP_DB_USER",
    "STRUCTURED_LOGGING": "ENABLE_STRUCTURED_LOGGING",
    "IDENTITY_CONTROLLED_REGISTRATION": "ENABLE_IDENTITY_CONTROLLED_REGISTRATION",
    "DR_CONFIRM": "DR_OPERATION_ACK",
    "ENABLE_BILLABLE_PHASE": "ENABLE_BILLABLE_OPERATIONS",
    "ASSISTANT_TIMEOUT": "ASSISTANT_TIMEOUT_SECONDS",
    "TOOLBOX_TIMEOUT": "TOOLBOX_TIMEOUT_SECONDS",
    "MIGRATION_TIMEOUT": "MIGRATION_TIMEOUT_SECONDS",
    "UPTIME_CHECK_PERIOD": "UPTIME_CHECK_PERIOD_MINUTES",
    "MONITORING_ALLOYDB_CPU_THRESHOLD": "MONITORING_ALLOYDB_CPU_THRESHOLD_PERCENT",
    "BUDGET_THRESHOLDS": "BUDGET_THRESHOLD_FRACTIONS",
    "MONITORING_5XX_RATE_THRESHOLD": "MONITORING_5XX_REQUESTS_PER_SECOND_THRESHOLD",
    "LIFECYCLE_JOB_NAME": "LIFECYCLE_JOB_PREFIX",
}
LOCAL_IDS = {"DEFAULT_TENANT_ID", "DEMO_SUBJECT_ID", "LOAD_TEST_TENANT_ID", "LOAD_TEST_SUBJECT_ID"}
OPTIONAL_COST_KEYS = (*MODEL_RATES, "AGENT_MAX_COST_USD")
SECRET_KEYS = {
    "ADMIN_DB_PASSWORD",
    "APP_DB_PASSWORD",
    "ANALYTICS_DB_PASSWORD",
    "PRIVACY_DB_PASSWORD",
    "CDC_DB_PASSWORD",
    "PSEUDONYMIZATION_KEY",
}


def _write_private(target: Path, text: str) -> None:
    """Create with restrictive permissions before writing any secret bytes."""
    descriptor, name = tempfile.mkstemp(prefix=".env.", dir=target.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def _validate_project(project_id: str) -> None:
    if not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", project_id) or project_id in {
        "your-project-id",
        "change-me",
    }:
        raise ValueError("A real Google Cloud project ID is required")


def initialize(
    project_id: str,
    force: bool = False,
    *,
    template: Path = TEMPLATE,
    target: Path = TARGET,
) -> Path:
    _validate_project(project_id)
    if target.exists() and not force:
        raise FileExistsError(f"{target} already exists; use --force to replace it")

    output: list[str] = []
    for line in template.read_text(encoding="utf-8").splitlines():
        key = line.partition("=")[0]
        if key in {"GOOGLE_CLOUD_PROJECT", "IDENTITY_PLATFORM_PROJECT_ID"}:
            output.append(f"{key}={project_id}")
            continue
        if key in LOCAL_IDS:
            output.append(f"{key}={uuid4()}")
            continue
        if key in SECRET_KEYS:
            output.append(f"{key}={secrets.token_urlsafe(36)}")
            continue
        output.append(line)

    _write_private(target, "\n".join(output) + "\n")
    return target


def rotate_secret(key: str, *, target: Path = TARGET) -> Path:
    """Replace one managed secret without printing or returning its value."""
    if key not in SECRET_KEYS:
        raise ValueError(f"Unsupported managed secret: {key}")
    if not target.exists():
        raise FileNotFoundError(f"{target} does not exist; initialize it first")

    output: list[str] = []
    replaced = False
    for line in target.read_text(encoding="utf-8").splitlines():
        if line.startswith(f"{key}="):
            output.append(f"{key}={secrets.token_urlsafe(36)}")
            replaced = True
        else:
            output.append(line)
    if not replaced:
        raise ValueError(f"{key} is missing from {target}")
    _write_private(target, "\n".join(output) + "\n")
    return target


def sync_missing(*, template: Path = TEMPLATE, target: Path = TARGET) -> Path:
    """Append newly introduced settings without changing existing local values."""
    if not target.exists():
        raise FileNotFoundError(f"{target} does not exist; initialize it first")
    current = target.read_text(encoding="utf-8").splitlines()
    existing = {
        line.partition("=")[0]: line.partition("=")[2]
        for line in current
        if line and not line.lstrip().startswith("#") and "=" in line
    }
    for old, new in RENAMED_SETTINGS.items():
        if old in existing and new not in existing:
            raise ValueError(f"Review the rename from {old} to {new} before synchronizing")
    additions: list[str] = []
    for line in template.read_text(encoding="utf-8").splitlines():
        if not line or line.lstrip().startswith("#") or "=" not in line:
            continue
        key = line.split("=", 1)[0]
        if key in existing:
            continue
        if key in OPTIONAL_COST_KEYS:
            # Append-only sync cannot assume the existing model has the template's prices.
            line = f"{key}="
        elif key in SECRET_KEYS:
            line = f"{key}={secrets.token_urlsafe(36)}"
        elif key == "IDENTITY_PLATFORM_PROJECT_ID" and existing.get("GOOGLE_CLOUD_PROJECT"):
            line = f"{key}={existing['GOOGLE_CLOUD_PROJECT']}"
        additions.append(line)
    if additions:
        content = "\n".join(current + [""] + additions) + "\n"
        _write_private(target, content)
    elif os.name != "nt":
        target.chmod(0o600)
    return target


# Only accept the literal assignments shared by Bash and python-dotenv.
# Reject directives, interpolation, multiple definitions and ambiguous quoting.
_ASSIGNMENT = re.compile(
    r"""([A-Z][A-Z0-9_]*)=([a-zA-Z0-9_./:,@=%+*-]*|"[^"\\$\x60]*"|'[^'\\$\x60]*')"""
)
_HOLD = {
    "ENVIRONMENT": "demo",
    "COST_PROFILE": "demo",
    "AUTH_MODE": "identity_platform",
    "ENABLE_IDENTITY_CONTROLLED_REGISTRATION": "true",
    "ENABLE_BILLABLE_OPERATIONS": "false",
    "ALLOYDB_ACTIVATION_POLICY": "NEVER",
    "ASSISTANT_MIN_INSTANCES": "0",
    "TOOLBOX_MIN_INSTANCES": "0",
    "ENABLE_SCHEDULED_LIFECYCLE": "false",
    "ENABLE_SCHEDULED_PRIVACY": "false",
    "ENABLE_WORKFLOW_DISPATCH": "false",
    "ENABLE_UPTIME_CHECK": "false",
    "ENABLE_DATASTREAM": "false",
    "ANALYTICS_BACKEND": "federated",
}


def _assignments(source: str) -> dict[str, str]:
    settings = {}
    for number, line in enumerate(source.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = _ASSIGNMENT.fullmatch(line)
        if not match or match[1] in settings:
            raise ValueError(f"Duplicate or unsupported assignment on line {number}")
        settings[match[1]] = match[2]
    return settings


def _literal(raw: str) -> str:
    return raw[1:-1] if raw.startswith(("'", '"')) else raw


def _repair_demo(values: dict[str, str], defaults: dict[str, str]) -> None:
    for old, new in RENAMED_SETTINGS.items():
        if old not in values:
            continue
        previous = values.pop(old)
        if new in {"DR_OPERATION_ACK", "ENABLE_BILLABLE_OPERATIONS"}:
            continue  # Never migrate a previous authorization.
        if new in values and _literal(values[new]) != _literal(previous):
            raise ValueError(f"Conflicting settings {old} and {new}")
        values.setdefault(new, previous)
    values.pop("BIGQUERY_MCP_URL", None)
    values.setdefault("IDENTITY_PLATFORM_PROJECT_ID", values.get("GOOGLE_CLOUD_PROJECT", ""))
    # Upgrade the retired global demo default as one unit. Never infer prices
    # for custom models, other endpoints or operator-supplied rate schedules.
    if (
        _literal(values.get("MODEL", "")) == "gemini-2.5-flash"
        and _literal(values.get("GOOGLE_GENAI_USE_VERTEXAI", "")) == "true"
        and _literal(values.get("GOOGLE_CLOUD_LOCATION", "")) == "global"
    ):
        if any(_literal(values.get(name, "")) for name in MODEL_RATES):
            raise ValueError("Review the retired MODEL and its explicit token prices together")
        values["MODEL"] = defaults["MODEL"]
        for name in MODEL_RATES:
            values[name] = defaults[name]
        if _literal(values.get("MODEL_TEMPERATURE", "")) == "0.2":
            values["MODEL_TEMPERATURE"] = defaults["MODEL_TEMPERATURE"]
    for key, default in defaults.items():
        values.setdefault(key, "" if key in OPTIONAL_COST_KEYS else default)
        if key.endswith("_ACK"):
            values[key] = "NOT_ACKNOWLEDGED"
    values["ENABLE_BILLABLE_OPERATIONS"] = "false"

    key = "PSEUDONYMIZATION_KEY"
    if _literal(values[key]) in {"", defaults[key]}:
        values[key] = secrets.token_urlsafe(36)

    if values["BIGQUERY_NATIVE_TABLE"] == "activity_events_native" and all(
        values[k] == defaults[k] for k in ("DATASTREAM_SOURCE_SCHEMA", "DATASTREAM_SOURCE_TABLE")
    ):
        values["BIGQUERY_NATIVE_TABLE"] = defaults["BIGQUERY_NATIVE_TABLE"]

    labels = defaults["RESOURCE_LABELS"]
    current = values["RESOURCE_LABELS"].split(",")
    if sorted(current) == sorted([*labels.split(","), "environment=demo"]):
        values["RESOURCE_LABELS"] = labels


def _check_demo(values: dict[str, str], *, repair: bool) -> list[str]:
    settings = {key: _literal(raw) for key, raw in values.items()}
    for key, value in settings.items():
        if key in _HOLD and value != _HOLD[key]:
            raise ValueError(f"Offline demo requires {key}={_HOLD[key]}")
        if key.endswith("_ACK") and value != "NOT_ACKNOWLEDGED":
            raise ValueError(f"Reset {key} before using the offline demo")
    for key in ("GOOGLE_CLOUD_PROJECT", "IDENTITY_PLATFORM_PROJECT_ID"):
        _validate_project(settings[key])
    resource_labels(settings["ENVIRONMENT"], settings["RESOURCE_LABELS"])
    for key in ("ENABLE_STRUCTURED_LOGGING", "ENABLE_CONTEXT_EMBEDDINGS", "ENABLE_REQUEST_LOGGING"):
        boolean(key, settings[key])
    note_embedding_spec(settings["EMBEDDING_MODEL"], settings["EMBEDDING_DIMENSIONS"])
    model_pricing(settings)
    model_temperature(settings["MODEL_TEMPERATURE"])
    validate_probe_limit(settings["PROBE_MAX_READ_LATENCY_MS"])
    pseudonymization_key(settings["PSEUDONYMIZATION_KEY"])
    for key in SECRET_KEYS:
        if len(settings[key]) < 24 or "change-me" in settings[key].lower():
            raise ValueError(f"Invalid private value for {key}")
    if len({settings[k] for k in SECRET_KEYS}) != len(SECRET_KEYS):
        raise ValueError("Managed secrets must be independent")

    occupied = {
        settings[k].lower()
        for k in ("DEFAULT_TENANT_ID", "DEMO_SUBJECT_ID", "BOOTSTRAP_IDP_SUBJECT")
    }
    for key in ("LOAD_TEST_TENANT_ID", "LOAD_TEST_SUBJECT_ID"):
        value = settings[key]
        if repair and (not value or value.lower() in occupied):
            value = values[key] = str(uuid4())
        try:
            parsed = UUID(value)
        except ValueError:
            raise ValueError(f"Invalid {key}") from None
        if not parsed.int or str(parsed) != value or value in occupied:
            raise ValueError(f"{key} must be a dedicated nonzero UUID")
        occupied.add(value)

    pending = []
    if not valid_owner_uid(settings["BOOTSTRAP_IDP_SUBJECT"]):
        pending.append("BOOTSTRAP_IDP_SUBJECT")
    if not valid_before_create_url(settings["IDENTITY_BEFORE_CREATE_URL"]):
        pending.append("IDENTITY_BEFORE_CREATE_URL")
    return pending


def demo_env(
    *, repair: bool = False, template: Path = TEMPLATE, target: Path = TARGET
) -> list[str]:
    """Check or explicitly migrate a private offline demo. Return pending identity keys."""
    if target.is_symlink():
        raise ValueError("Refusing a linked environment file")
    original = target.read_bytes()
    source = original.decode("utf-8-sig")
    defaults = _assignments(template.read_text(encoding="utf-8"))
    values = _assignments(source)
    if repair:
        if any(_literal(values.get(k, "")) != "demo" for k in ("ENVIRONMENT", "COST_PROFILE")):
            raise ValueError("Only explicit demo profiles can be migrated")
        _repair_demo(values, defaults)
    if values.keys() != defaults.keys():
        missing = len(defaults.keys() - values.keys())
        extra = len(values.keys() - defaults.keys())
        raise ValueError(
            f"Review demo settings against .env.example ({missing} missing, {extra} unrecognized)"
        )
    for key, default in defaults.items():
        if key in OPTIONAL_COST_KEYS or key == "BOOTSTRAP_IDP_SUBJECT":
            continue
        if default and not _literal(values[key]):
            if not (repair and key in {"LOAD_TEST_TENANT_ID", "LOAD_TEST_SUBJECT_ID"}):
                raise ValueError(f"{key} cannot be empty")
    pending = _check_demo(values, repair=repair)
    if repair:
        # Keep operator comments and the existing layout. Append new keys in template order.
        remaining = values.copy()
        output = []
        for line in source.splitlines():
            match = _ASSIGNMENT.fullmatch(line)
            if not match:
                output.append(line)
                continue
            key = RENAMED_SETTINGS.get(match[1], match[1])
            if key in remaining:
                output.append(f"{key}={remaining.pop(key)}")
        if remaining:
            output.extend(["", "# Additional settings from .env.example"])
            output.extend(f"{key}={remaining[key]}" for key in defaults if key in remaining)
        result = "\n".join(output) + "\n"
        if result.encode("utf-8") != original:
            if target.read_bytes() != original:
                raise ValueError("Private configuration changed during migration")
            _write_private(target, result)
    return pending


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--project")
    mode.add_argument("--sync", action="store_true")
    mode.add_argument("--rotate-secret", choices=sorted(SECRET_KEYS))
    mode.add_argument("--check-demo", action="store_true", help="Inspect offline demo settings")
    mode.add_argument("--migrate-demo", action="store_true", help="Repair a reviewed offline demo")
    parser.add_argument("--force", action="store_true")
    arguments = parser.parse_args()
    if arguments.force and not arguments.project:
        parser.error("--force only applies to --project")
    if arguments.check_demo or arguments.migrate_demo:
        try:
            pending = demo_env(repair=arguments.migrate_demo)
        except (OSError, ValueError) as error:
            parser.error(str(error))
        print("[OK] Offline demo settings checked. Billable operations disabled.")
        if pending:
            print("Deployment blocked pending private identity settings: " + ", ".join(pending))
        return
    if arguments.rotate_secret:
        path = rotate_secret(arguments.rotate_secret)
        print(f"[OK] Rotated {arguments.rotate_secret} in {path} without displaying it.")
        return
    if arguments.sync:
        path = sync_missing()
        print(f"[OK] Added missing settings to {path} without changing existing values.")
        return
    path = initialize(arguments.project, arguments.force)
    print(f"[OK] Created {path}. Review cost and resource settings before deployment.")


if __name__ == "__main__":
    main()
