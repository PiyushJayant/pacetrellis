"""Validate a protected, release-specific operation before provider access."""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import stat
import subprocess
import sys
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
STORE = Path("/etc/pacetrellis/approvals")
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@+-]{0,127}")
SHA256 = re.compile(r"[0-9a-f]{64}")
RESOURCE_KEYS = """
GOOGLE_CLOUD_PROJECT ENVIRONMENT COST_PROFILE REGION ASSISTANT_SERVICE_NAME
TOOLBOX_SERVICE_NAME MIGRATION_JOB_NAME LIFECYCLE_JOB_PREFIX PRIVACY_JOB_NAME
ALLOYDB_CLUSTER ALLOYDB_INSTANCE BIGQUERY_DATASET BIGQUERY_CONNECTION_ID
BIGQUERY_ANALYTICS_PROCEDURE BUDGET_NAME BUDGET_AMOUNT
""".split()
OPTIONAL_KEYS = """
ANALYTICS_OPERATION ANALYTICS_APPROVAL_SHA256 ANALYTICS_SNAPSHOT_DIR
ANALYTICS_CONNECTION_USER ANALYTICS_CONNECTION_SECRET ANALYTICS_CONNECTION_SECRET_VERSION
ANALYTICS_ALLOYDB_INSTANCE ALLOYDB_DATABASE ASSISTANT_SA_NAME TOOLBOX_SA_NAME
AR_REPO VPC_NETWORK VPC_SUBNET PSA_RANGE_NAME DISPATCH_QUEUE DISPATCH_SCHEDULER_NAME
WORKER_SERVICE_NAME IDENTITY_PLATFORM_PROJECT_ID MIGRATION_SA_NAME PRIVACY_SA_NAME
LIFECYCLE_SA_NAME SCHEDULER_SA_NAME KMS_KEYRING KMS_ALLOYDB_KEY KMS_BIGQUERY_KEY
KMS_SECRET_KEY SERVICE_PERIMETER_NAME
CLEANUP_INVENTORY_SHA256 CLEANUP_INVENTORY_PATH LOAD_INVENTORY_SHA256 LOAD_INVENTORY_PATH
ROLLOUT_BASELINE_SHA256 ROLLOUT_CHANGE_SHA256 SHUTDOWN_DRAIN_SHA256 SHUTDOWN_UPTIME_NAME
CDC_RESUME_RUN_ID CDC_RESUME_LSN
CDC_TRIGGER_EVIDENCE_PATH CDC_TRIGGER_EVIDENCE_SHA256 DR_RESTORE_CLUSTER DR_RESTORE_INSTANCE
DATASTREAM_LOCATION DATASTREAM_STREAM DATASTREAM_SOURCE_PROFILE DATASTREAM_DESTINATION_PROFILE
DATASTREAM_PRIVATE_CONNECTION DATASTREAM_PUBLICATION DATASTREAM_REPLICATION_SLOT
STAGING_PROJECT PRODUCTION_PROJECT STAGING_ASSISTANT_HOST PRODUCTION_ASSISTANT_HOST
""".split()
BILLING_GATES = {
    "CLOUD_OPERATION_ACTIVE": "true",
    "ENABLE_BILLABLE_OPERATIONS": "true",
    "BILLING_ACK": "I_ACKNOWLEDGE_GCP_CHARGES",
}


def _unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in items:
        if key in result:
            raise ValueError()
        result[key] = value
    return result


def _reviewed_bytes(digest: str) -> bytes:
    # An operator-supplied path or digest alone cannot establish independent review.
    uid = getattr(os, "geteuid", lambda: 0)()
    if os.name != "posix" or not SHA256.fullmatch(digest) or uid == 0:
        raise ValueError()
    path = STORE / (digest + ".json")
    for directory in path.parents:
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError()
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
            or info.st_size > 65536):
        raise ValueError()
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError()
    return data


def _operator() -> str:
    if os.name != "posix":
        raise ValueError()
    uid = getattr(os, "geteuid", lambda: 0)()
    login = importlib.import_module("pwd").getpwuid(uid).pw_name
    if os.getenv("GITHUB_ACTIONS") == "true":
        actor = os.environ["GITHUB_ACTOR"]
        if actor != os.environ["GITHUB_TRIGGERING_ACTOR"] or not IDENTIFIER.fullmatch(actor):
            raise ValueError()
        return f"{login}+{actor}"
    return login


def _release() -> str:
    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", *args], cwd=ROOT, text=True, stderr=subprocess.DEVNULL, timeout=15,
            env={"PATH": os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1",
                 "GIT_CONFIG_GLOBAL": os.devnull, "GIT_OPTIONAL_LOCKS": "0"},
        ).strip()

    commit = git("rev-parse", "--verify", "HEAD")
    if (not re.fullmatch("[0-9a-f]{40}", commit)
            or git("status", "--porcelain", "--untracked-files=all")
            or any(os.getenv(key, commit) != commit for key in ("GITHUB_SHA", "RELEASE_SHA"))):
        raise ValueError()
    return commit


def _identity_scope(action: str, values: dict[str, str]) -> None:
    """Bind the actual runtime principal and API operations to independent review."""
    runtime = action in {"assistant", "bootstrap-assistant", "deploy", "full", "provision"}
    if not runtime and action not in {"identity", "migrate"}:
        return
    project = values["GOOGLE_CLOUD_PROJECT"]
    mode = os.environ["AUTH_MODE"]
    if mode not in {"disabled", "identity_platform"}:
        raise ValueError()
    private = any(values[key].lower() in {"staging", "production"}
                  for key in ("ENVIRONMENT", "COST_PROFILE"))
    if private and mode != "identity_platform":
        raise ValueError()
    values["AUTH_MODE"] = mode
    if runtime:
        account = values["ASSISTANT_SA_NAME"]
        app = os.environ["APP_MODE"]
        secret = os.getenv("IDENTITY_PLATFORM_WEB_API_KEY_SECRET", "")
        if (not re.fullmatch(r"[a-z][a-z0-9-]*[a-z0-9]", account)
                or app not in {"analytics_only", "full"}
                or account in {values.get(key) for key in (
                    "TOOLBOX_SA_NAME", "MIGRATION_SA_NAME", "PRIVACY_SA_NAME",
                    "LIFECYCLE_SA_NAME", "SCHEDULER_SA_NAME",
                )}):
            raise ValueError()
        values["APP_MODE"] = app
        values["identity_runtime_account"] = f"{account}@{project}.iam.gserviceaccount.com"
        values["identity_runtime_capabilities"] = "none"
        if mode == "identity_platform":
            values["identity_runtime_capabilities"] = "accounts:lookup"
        if private and app == "full" and not secret:
            raise ValueError()
        if secret:
            if (mode != "identity_platform" or app != "full"
                    or not re.fullmatch(r"[A-Za-z0-9_-]{1,255}", secret)):
                raise ValueError()
            values["IDENTITY_PLATFORM_WEB_API_KEY_SECRET"] = secret
            values["identity_runtime_capabilities"] = "accounts:lookup,accounts:update"
    if mode == "disabled" and action != "identity":
        return
    realm = os.getenv("IDENTITY_PLATFORM_TENANT_ID", "")
    if (values["IDENTITY_PLATFORM_PROJECT_ID"] != project
            or not re.fullmatch(r"[A-Za-z0-9_-]*", realm)):
        raise ValueError()
    values["IDENTITY_PLATFORM_TENANT_ID"] = realm
    if action != "migrate":
        for key in ("IDENTITY_TENANT_CLAIM", "IDENTITY_ROLE_CLAIM"):
            values[key] = os.environ[key]
        if private and os.getenv("ENABLE_IDENTITY_CONTROLLED_REGISTRATION") != "true":
            raise ValueError()
    if action in {"identity", "deploy", "full", "migrate"}:
        # Bootstrap operates on a specific person. Keep the UID out of the review record.
        subject = os.environ["BOOTSTRAP_IDP_SUBJECT"]
        if not subject or subject != subject.strip() or len(subject) > 128:
            raise ValueError()
        values["identity_bootstrap_subject_sha256"] = hashlib.sha256(subject.encode()).hexdigest()
        values["DEFAULT_TENANT_ID"] = os.environ["DEFAULT_TENANT_ID"]


def validate_staging_profile(env: Mapping[str, str]) -> None:
    """Staging prerequisites apply to every action, including zero-spend operations."""
    if not any(env[key].lower() == "staging" for key in ("ENVIRONMENT", "COST_PROFILE")):
        return
    if env["ENVIRONMENT"] != "staging" or env["COST_PROFILE"] != "staging":
        raise ValueError("ENVIRONMENT and COST_PROFILE must both be staging")
    for key in ("STAGING_PROJECT", "PRODUCTION_PROJECT"):
        if not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", env.get(key, "")):
            raise ValueError(f"{key} must identify a project for staging")
    if env["STAGING_PROJECT"] != env["GOOGLE_CLOUD_PROJECT"]:
        raise ValueError("STAGING_PROJECT must match GOOGLE_CLOUD_PROJECT")
    if env["PRODUCTION_PROJECT"] == env["STAGING_PROJECT"]:
        raise ValueError("PRODUCTION_PROJECT must differ from STAGING_PROJECT")
    if env.get("AUTH_MODE") != "identity_platform" or env.get("APP_MODE") != "full":
        raise ValueError("Staging requires AUTH_MODE=identity_platform and APP_MODE=full")


def _resources(action: str) -> dict[str, str]:
    values = {name: os.environ[name] for name in RESOURCE_KEYS}
    if not all(values.values()):
        raise ValueError()
    values.update({key: os.environ[key] for key in OPTIONAL_KEYS if os.getenv(key)})
    _identity_scope(action, values)
    validate_staging_profile(os.environ)
    if action == "suspend" and os.getenv("CLOUD_OPERATION_TARGET") == "first-install":
        if (
            values["ENVIRONMENT"] != "staging"
            or os.environ["ENABLE_DATASTREAM"] != "false"
            or os.environ["ENABLE_WORKFLOW_DISPATCH"] != "false"
            or any(os.getenv(key) for key in (
                "WORKER_SERVICE_NAME", "DISPATCH_QUEUE", "DISPATCH_SCHEDULER_NAME",
                "SHUTDOWN_DRAIN_PATH", "SHUTDOWN_DRAIN_SHA256", "SHUTDOWN_UPTIME_NAME",
            ))
        ):
            raise ValueError()
        values["ALLOYDB_READ_POOL"] = os.environ["ALLOYDB_READ_POOL"]
        values["ENABLE_ALLOYDB_READ_POOL"] = os.environ["ENABLE_ALLOYDB_READ_POOL"]
    if values["ENVIRONMENT"] == "staging" and action in {
        "runtime-promote", "promote", "runtime-probe",
    }:
        raise ValueError()
    if action == "staging-probe":
        keys = ("STAGING_SMOKE_ID_TOKEN", "STAGING_ASSISTANT_INVOKER_TOKEN")
        tokens = [os.environ[k] for k in keys]
        if (tokens[0] == tokens[1] or not all(re.fullmatch(r"[A-Za-z0-9_.-]{1,8192}", t)
                                             for t in tokens)
                or values["STAGING_ASSISTANT_HOST"] == values["PRODUCTION_ASSISTANT_HOST"]
                or values["ENVIRONMENT"] != "staging" or values["COST_PROFILE"] != "staging"
                or not all(re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*\.run\.app", values[k])
                           for k in ("STAGING_ASSISTANT_HOST", "PRODUCTION_ASSISTANT_HOST"))):
            raise ValueError()
        for role, token in zip(("user", "invoker"), tokens, strict=True):
            values[role + "_sha256"] = hashlib.sha256(token.encode()).hexdigest()
    return values


def verify_operation(action: str, *, preflight: bool = False) -> None:
    """Require exact scope, including the configuration bytes and externally pinned evidence."""
    try:
        data = _reviewed_bytes(os.environ["CLOUD_APPROVAL_SHA256"])
        target = os.getenv("CLOUD_OPERATION_TARGET", "")
        if action in {"rollback", "privacy-erase", "cdc-reconcile", "runtime-promote"}:
            if not target:
                raise ValueError()
        elif target and (action, target) != ("suspend", "first-install"):
            raise ValueError()
        if action == "cleanup" and not SHA256.fullmatch(os.environ["CLEANUP_INVENTORY_SHA256"]):
            raise ValueError()
        if action in {"load", "runtime-promote"} and not SHA256.fullmatch(
            os.environ["LOAD_INVENTORY_SHA256"]
        ):
            raise ValueError()
        record = json.loads(data, object_pairs_hook=_unique)
        sole = record.get("schema") == "operation/sole-v1"
        if sole:
            from setup import maintainer

            # General deployment commands also select the reporting backend.
            if action not in maintainer.EMERGENCY and (
                os.getenv("ANALYTICS_BACKEND") != "federated"
                or os.getenv("ENABLE_DATASTREAM") != "false"
            ):
                raise ValueError()
            approval = record
            record = maintainer.load_request(approval)
            maintainer.validate_decision(approval, record, datetime.now(UTC))
            if preflight:
                maintainer.preflight(approval, record)
            else:
                maintainer.require_active(approval)
            for key in ("observed_at", "ci_run_id", "build_run_id"):
                record.pop(key, None)
            for key in ("prepared_at", "cutoff_at", "host", "exposure"):
                record.pop(key)
            issued = datetime.fromisoformat(approval["issued_at"])
        else:
            issued = datetime.fromisoformat(record.pop("issued_at"))
        expected = {
            "schema": maintainer.REQUEST if sole else "operation/v1", "action": action,
            "target": os.getenv("CLOUD_OPERATION_TARGET", ""), "operator": _operator(),
            "resources": _resources(action), "release": _release(),
            "config_sha256": hashlib.sha256((ROOT / ".env").read_bytes()).hexdigest(),
        }
        for key, value in expected.items():
            if record.pop(key) != value:
                raise ValueError()
        reviewer = "" if sole else record.pop("reviewer")
        owner = record.pop("cleanup_owner")
        authority = record.pop("cleanup_authority")
        billing_owner = record.pop("billing_disablement_owner")
        rollback = record.pop("rollback_target")
        cap = record.pop("spend_cap_minor")
        stop = record.pop("stop_at_minor")
        currency = record.pop("currency")
        expires = datetime.fromisoformat(record.pop("expires_at"))
        now = datetime.now(UTC)
        emergency = action in {"suspend", "cost-status"}
        identities = (owner, authority, billing_owner, rollback)
        operator = str(expected["operator"]).casefold()
        if not sole and (
            not IDENTIFIER.fullmatch(reviewer)
            or reviewer.casefold() in {operator, *operator.split("+")}
        ):
            raise ValueError()
        if emergency and (sole or target == "first-install") and (
            os.environ["ENABLE_BILLABLE_OPERATIONS"] != "false"
            or os.environ["BILLING_ACK"] != "NOT_ACKNOWLEDGED"
            or os.environ["ALLOYDB_ACTIVATION_POLICY"] != "NEVER"
        ):
            raise ValueError()
        if (record or not all(IDENTIFIER.fullmatch(x) for x in identities)
                or not issued <= now < expires <= issued + timedelta(hours=24)
                or type(cap) is not int or type(stop) is not int
                or not re.fullmatch("[A-Z]{3}", currency)
                or not os.environ["BUDGET_AMOUNT"].endswith(currency)
                or (emergency and (cap != 0 or stop != 0))
                or (not emergency and not 0 < stop <= cap)):
            raise ValueError()
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError,
            IndexError, OverflowError, subprocess.SubprocessError):
        raise RuntimeError(
            "Cloud operation requires independent approval or a supervised staging decision"
        ) from None


def require_cloud_approval(project: str, *actions: str) -> None:
    if (
        any(os.getenv(name) != expected for name, expected in BILLING_GATES.items())
        or not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", project)
        or project != os.getenv("GOOGLE_CLOUD_PROJECT")
        or project != os.getenv("CLOUD_APPROVED_PROJECT")
        or not os.getenv("CLOUD_APPROVED_ACTION")
        or os.getenv("CLOUD_APPROVED_ACTION") not in actions
    ):
        raise RuntimeError("Cloud operation requires explicit approval for this action and project")
    verify_operation(os.environ["CLOUD_APPROVED_ACTION"])


if __name__ == "__main__":
    try:
        if len(sys.argv) != 2 and sys.argv[2:] != ["--preflight"]:
            sys.exit("Invalid operation arguments.")
        sys.path.insert(0, str(ROOT))
        verify_operation(sys.argv[1], preflight=len(sys.argv) == 3)
    except (RuntimeError, IndexError):
        sys.exit("Cloud operation approval missing, invalid or out of scope.")
