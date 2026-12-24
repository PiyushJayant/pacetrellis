"""Validated runtime configuration for Productivity Intelligence Platform."""

from __future__ import annotations

import os
import re
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv

from productivity_intelligence.analytics_contract import (
    parse_scan_bytes_per_day,
    require_query_budget,
)

VALID_APP_MODES = {"full", "prototype"}
VALID_AUTH_MODES = {"disabled", "identity_platform"}
VALID_ANALYTICS_BACKENDS = {"federated", "native"}

load_dotenv(Path(__file__).parents[1] / ".env", override=False)


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ValueError(f"{name} is required")
    return value


def _integer(name: str) -> int:
    raw = _required(name)
    try:
        value = int(raw)
    except ValueError as error:
        raise ValueError(f"{name} must be an integer") from error
    if value < 0:
        raise ValueError(f"{name} must be non-negative")
    return value


def _positive_integer(name: str) -> int:
    value = _integer(name)
    if value < 1:
        raise ValueError(f"{name} must be greater than zero")
    return value


def _float(name: str) -> float:
    raw = _required(name)
    try:
        value = float(raw)
    except ValueError as error:
        raise ValueError(f"{name} must be a number") from error
    if name == "MODEL_TEMPERATURE" and not 0 <= value <= 2:
        raise ValueError("MODEL_TEMPERATURE must be between 0 and 2")
    return value


def _boolean(name: str) -> bool:
    raw = _required(name).lower()
    if raw not in {"true", "false"}:
        raise ValueError(f"{name} must be true or false")
    return raw == "true"


def _timezone(name: str) -> str:
    value = _required(name)
    try:
        ZoneInfo(value)
    except ZoneInfoNotFoundError as error:
        raise ValueError(f"{name} must be a valid IANA timezone") from error
    return value


def _log_level(name: str) -> str:
    value = _required(name).upper()
    if value not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
        raise ValueError(f"{name} must be DEBUG, INFO, WARNING, ERROR, or CRITICAL")
    return value


def _header_name(name: str) -> str:
    value = _required(name)
    if not re.fullmatch(r"[A-Za-z0-9-]+", value):
        raise ValueError(f"{name} must be a valid HTTP header name")
    return value


def _sql_identifier(name: str) -> str:
    value = _required(name)
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
        raise ValueError(f"{name} must be a valid SQL identifier")
    return value


def _optional(name: str) -> str:
    return os.getenv(name, "").strip()


def _budget_limit(name: str, default: int) -> int:
    value = _optional(name)
    if not value:
        return default
    if not re.fullmatch(r"[1-9][0-9]{0,8}", value):
        raise ValueError(f"{name} must be a positive integer of at most nine digits")
    return int(value)


def _amount(name: str) -> Decimal | None:
    value = _optional(name)
    if not value:
        return None
    if not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,9})?", value) or Decimal(value) <= 0:
        raise ValueError(f"{name} must be a positive decimal with up to nine places")
    return Decimal(value)


def _uuid(name: str) -> uuid.UUID:
    value = _required(name)
    try:
        return uuid.UUID(value)
    except ValueError as error:
        raise ValueError(f"{name} must be a UUID") from error


def _secret(name: str, minimum_length: int = 32) -> str:
    value = _required(name)
    if value.startswith(("change-me", "replace-", "your-")):
        if os.getenv("ENVIRONMENT", "").lower() == "production":
            raise ValueError(f"{name} is still a placeholder")
    elif len(value) < minimum_length:
        raise ValueError(f"{name} must be at least {minimum_length} characters")
    return value


@dataclass(frozen=True)
class Settings:
    app_mode: str
    model: str
    embedding_model: str
    google_cloud_project: str
    region: str
    toolbox_url: str
    toolbox_audience: str
    bigquery_dataset: str
    bigquery_analytics_procedure: str
    router_max_output_tokens: int
    router_thinking_budget: int
    specialist_max_output_tokens: int
    specialist_thinking_budget: int
    analytics_max_output_tokens: int
    analytics_thinking_budget: int
    analytics_max_range_days: int
    analytics_query_timeout_seconds: int
    analytics_max_bytes_billed: int
    analytics_scan_bytes_per_day: int | None
    agent_context_max_events: int
    model_temperature: float
    default_timezone: str
    default_page_size: int
    log_level: str
    structured_logging: bool
    enable_request_logging: bool
    request_id_header: str
    auth_mode: str
    identity_platform_project_id: str
    identity_platform_tenant_id: str
    identity_platform_web_api_key: str = field(repr=False)
    identity_tenant_claim: str
    identity_role_claim: str
    default_tenant_id: uuid.UUID
    demo_subject_id: uuid.UUID
    auth_clock_skew_seconds: int
    analytics_backend: str
    bigquery_native_tvf: str
    analytics_retry_attempts: int
    analytics_retry_base_seconds: float
    analytics_retry_max_seconds: float
    pseudonymization_key: str
    privacy_retention_days: int
    taxonomy_version: str
    agent_max_model_calls: int
    agent_max_elapsed_seconds: int
    agent_max_total_tokens: int
    agent_max_cost_usd: Decimal | None
    model_input_usd_per_million: Decimal | None
    model_output_usd_per_million: Decimal | None

    @classmethod
    def from_env(cls) -> "Settings":
        app_mode = _required("APP_MODE").lower()
        if app_mode not in VALID_APP_MODES:
            raise ValueError(
                f"APP_MODE must be one of {sorted(VALID_APP_MODES)}, got {app_mode!r}"
            )

        model = _required("MODEL")
        auth_mode = _required("AUTH_MODE").lower()
        if auth_mode not in VALID_AUTH_MODES:
            raise ValueError(
                f"AUTH_MODE must be one of {sorted(VALID_AUTH_MODES)}, "
                f"got {auth_mode!r}"
            )
        identity_project = _optional("IDENTITY_PLATFORM_PROJECT_ID")
        claim_names = {_required("IDENTITY_TENANT_CLAIM"), _required("IDENTITY_ROLE_CLAIM")}
        if len(claim_names) != 2 or claim_names & {
            "app_membership_id", "iss", "sub", "aud", "iat", "exp", "auth_time", "firebase",
        }:
            raise ValueError("Identity claim names must be distinct and non-reserved")
        if auth_mode == "identity_platform" and not identity_project:
            raise ValueError(
                "IDENTITY_PLATFORM_PROJECT_ID is required when AUTH_MODE is "
                "identity_platform"
            )
        if auth_mode == "disabled" and any(
            _optional(key).lower() in {"production", "staging"}
            for key in ("ENVIRONMENT", "COST_PROFILE")
        ):
            raise ValueError("AUTH_MODE=disabled is forbidden in production and staging")
        analytics_backend = _required("ANALYTICS_BACKEND").lower()
        if analytics_backend not in VALID_ANALYTICS_BACKENDS:
            raise ValueError(
                "ANALYTICS_BACKEND must be federated or native"
            )

        max_days = _positive_integer("ANALYTICS_MAX_RANGE_DAYS")
        timeout = _positive_integer("ANALYTICS_QUERY_TIMEOUT_SECONDS")
        max_bytes = _positive_integer("ANALYTICS_MAX_BYTES_BILLED")
        scan_bytes = parse_scan_bytes_per_day(os.getenv("ANALYTICS_SCAN_BYTES_PER_DAY"))
        require_query_budget(
            1, max_days=max_days, timeout_seconds=timeout, max_bytes=max_bytes,
            scan_bytes_per_day=scan_bytes,
        )
        cost = _amount("AGENT_MAX_COST_USD")
        input_rate = _amount("MODEL_INPUT_USD_PER_MILLION")
        output_rate = _amount("MODEL_OUTPUT_USD_PER_MILLION")
        if any((cost, input_rate, output_rate)) and not (input_rate and output_rate):
            raise ValueError("Set MODEL_INPUT_USD_PER_MILLION and MODEL_OUTPUT_USD_PER_MILLION")

        return cls(
            app_mode=app_mode,
            model=model,
            embedding_model=_required("EMBEDDING_MODEL"),
            google_cloud_project=_required("GOOGLE_CLOUD_PROJECT"),
            region=_required("REGION"),
            toolbox_url=_required("TOOLBOX_URL").rstrip("/"),
            toolbox_audience=_required("TOOLBOX_AUDIENCE").rstrip("/"),
            bigquery_dataset=_sql_identifier("BIGQUERY_DATASET"),
            bigquery_analytics_procedure=_sql_identifier(
                "BIGQUERY_ANALYTICS_PROCEDURE"
            ),
            router_max_output_tokens=_integer("ROUTER_MAX_OUTPUT_TOKENS"),
            router_thinking_budget=_integer("ROUTER_THINKING_BUDGET"),
            specialist_max_output_tokens=_integer("SPECIALIST_MAX_OUTPUT_TOKENS"),
            specialist_thinking_budget=_integer("SPECIALIST_THINKING_BUDGET"),
            analytics_max_output_tokens=_integer("ANALYTICS_MAX_OUTPUT_TOKENS"),
            analytics_thinking_budget=_integer("ANALYTICS_THINKING_BUDGET"),
            analytics_max_range_days=max_days,
            analytics_query_timeout_seconds=timeout,
            analytics_max_bytes_billed=max_bytes,
            analytics_scan_bytes_per_day=scan_bytes,
            agent_context_max_events=_positive_integer("AGENT_CONTEXT_MAX_EVENTS"),
            agent_max_model_calls=_budget_limit("AGENT_MAX_MODEL_CALLS", 12),
            agent_max_elapsed_seconds=_budget_limit("AGENT_MAX_ELAPSED_SECONDS", 120),
            agent_max_total_tokens=_budget_limit("AGENT_MAX_TOTAL_TOKENS", 65536),
            agent_max_cost_usd=cost,
            model_input_usd_per_million=input_rate,
            model_output_usd_per_million=output_rate,
            model_temperature=_float("MODEL_TEMPERATURE"),
            default_timezone=_timezone("DEFAULT_TIMEZONE"),
            default_page_size=_positive_integer("DEFAULT_PAGE_SIZE"),
            log_level=_log_level("LOG_LEVEL"),
            structured_logging=_boolean("STRUCTURED_LOGGING"),
            enable_request_logging=_boolean("ENABLE_REQUEST_LOGGING"),
            request_id_header=_header_name("REQUEST_ID_HEADER"),
            auth_mode=auth_mode,
            identity_platform_project_id=identity_project,
            identity_platform_tenant_id=_optional("IDENTITY_PLATFORM_TENANT_ID"),
            identity_platform_web_api_key=_optional("IDENTITY_PLATFORM_WEB_API_KEY"),
            identity_tenant_claim=_required("IDENTITY_TENANT_CLAIM"),
            identity_role_claim=_required("IDENTITY_ROLE_CLAIM"),
            default_tenant_id=_uuid("DEFAULT_TENANT_ID"),
            demo_subject_id=_uuid("DEMO_SUBJECT_ID"),
            auth_clock_skew_seconds=_integer("AUTH_CLOCK_SKEW_SECONDS"),
            analytics_backend=analytics_backend,
            bigquery_native_tvf=_sql_identifier("BIGQUERY_NATIVE_TVF"),
            analytics_retry_attempts=_positive_integer(
                "ANALYTICS_RETRY_ATTEMPTS"
            ),
            analytics_retry_base_seconds=_float(
                "ANALYTICS_RETRY_BASE_SECONDS"
            ),
            analytics_retry_max_seconds=_float(
                "ANALYTICS_RETRY_MAX_SECONDS"
            ),
            pseudonymization_key=_secret("PSEUDONYMIZATION_KEY"),
            privacy_retention_days=_positive_integer("PRIVACY_RETENTION_DAYS"),
            taxonomy_version=_sql_identifier("TAXONOMY_VERSION"),
        )


settings = Settings.from_env()
