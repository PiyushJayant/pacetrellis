"""Deterministic, read-only activity analytics tools."""

from __future__ import annotations

import json
import logging
from datetime import date

from google.api_core.exceptions import (
    DeadlineExceeded,
    GatewayTimeout,
    GoogleAPIError,
    InternalServerError,
    ResourceExhausted,
    ServiceUnavailable,
    TooManyRequests,
)
from google.auth.exceptions import GoogleAuthError
from google.cloud import bigquery

from pacetrellis.analytics_contract import (
    require_query_budget,
    require_retained_start,
    validate_rows,
)
from pacetrellis.config import settings
from pacetrellis.identity import (
    current_subject_id,
    current_subject_token,
    current_tenant_id,
    current_tenant_token,
)
from pacetrellis.resilience import retry_with_backoff

VALID_GRAINS = {"day", "month"}
TRANSIENT_BIGQUERY_ERRORS = (
    DeadlineExceeded,
    GatewayTimeout,
    InternalServerError,
    ResourceExhausted,
    ServiceUnavailable,
    TooManyRequests,
    TimeoutError,
)
LOGGER = logging.getLogger(__name__)


class AnalyticsUnavailableError(RuntimeError):
    """Safe, user-facing analytics dependency failure."""


def _iso_date(value: str, field: str) -> date:
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError
        return parsed
    except (TypeError, ValueError) as error:
        raise ValueError(f"{field} must use YYYY-MM-DD format") from error


def get_pacetrellis_trends(
    start_date: str,
    end_date: str,
    grain: str,
) -> str:
    """Return personal activity by day or month within raw activity retention.

    Both backends count events. Only federated reports include the status at
    the reporting end of tasks created in each period. Never divide completion
    events by creation events to infer a task completion rate.

    Args:
        start_date: Inclusive reporting start date in YYYY-MM-DD format.
        end_date: Inclusive reporting end date in YYYY-MM-DD format.
        grain: Result grouping: "day" or "month".

    Returns:
        JSON containing the confirmed period, grain, and chronological rows.
    """

    start = _iso_date(start_date, "start_date")
    end = _iso_date(end_date, "end_date")
    if end < start:
        raise ValueError("end_date must not be before start_date")
    range_days = (end - start).days + 1
    require_query_budget(
        range_days, max_days=settings.analytics_max_range_days,
        timeout_seconds=settings.analytics_query_timeout_seconds,
        max_bytes=settings.analytics_max_bytes_billed,
        scan_bytes_per_day=settings.analytics_scan_bytes_per_day,
    )
    if grain not in VALID_GRAINS:
        raise ValueError(f"grain must be one of {sorted(VALID_GRAINS)}")
    require_retained_start(start, settings.default_timezone, settings.privacy_retention_days)

    dataset = f"{settings.google_cloud_project}.{settings.bigquery_dataset}"
    if settings.analytics_backend == "federated":
        query = (
            f"CALL `{dataset}.{settings.bigquery_analytics_procedure}`"
            "(@start_date, @end_date, @grain, @tenant_id, @subject_id)"
        )
    else:
        query = (
            f"SELECT * FROM `{dataset}.{settings.bigquery_native_tvf}`"
            "(@start_date, @end_date, @grain, @tenant_token, @subject_token)"
        )
    job_config = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("start_date", "DATE", start),
            bigquery.ScalarQueryParameter("end_date", "DATE", end),
            bigquery.ScalarQueryParameter("grain", "STRING", grain),
            bigquery.ScalarQueryParameter(
                "tenant_id" if settings.analytics_backend == "federated"
                else "tenant_token",
                "STRING",
                current_tenant_id()
                if settings.analytics_backend == "federated"
                else current_tenant_token(),
            ),
            bigquery.ScalarQueryParameter(
                "subject_id" if settings.analytics_backend == "federated"
                else "subject_token",
                "STRING",
                current_subject_id() if settings.analytics_backend == "federated"
                else current_subject_token(),
            ),
        ]
    )
    job_config.job_timeout_ms = settings.analytics_query_timeout_seconds * 1000
    job_config.maximum_bytes_billed = settings.analytics_max_bytes_billed
    job_config.use_query_cache = False
    job_config.labels = {
        "application": "pacetrellis",
        "component": "analytics-agent",
        "backend": settings.analytics_backend,
        "contract": (
            "v2" if settings.analytics_backend == "federated" else "v3"
        ),
    }
    client = None
    try:
        client = bigquery.Client(project=settings.google_cloud_project)
        # A timed-out submission might have committed. Retry reads of this
        # job only and disable SDK replacement jobs.
        job = client.query(query, job_config=job_config, location=settings.region, job_retry=None)

        def read_job():
            return job.result(
                timeout=settings.analytics_query_timeout_seconds,
                max_results=range_days + 1,
            )

        result = retry_with_backoff(
            read_job,
            attempts=settings.analytics_retry_attempts,
            base_seconds=settings.analytics_retry_base_seconds,
            max_seconds=settings.analytics_retry_max_seconds,
            retryable=TRANSIENT_BIGQUERY_ERRORS,
        )
        try:
            rows = validate_rows(
                result, start, end, grain, backend=settings.analytics_backend,
                timezone=settings.default_timezone,
            )
        except (ValueError, TypeError, OverflowError, AttributeError):
            raise AnalyticsUnavailableError(
                "Activity analytics returned an invalid result shape."
            ) from None
    except AnalyticsUnavailableError:
        raise
    except (GoogleAPIError, GoogleAuthError, TimeoutError, ConnectionError, OSError):
        LOGGER.warning(
            "Bounded activity analytics query failed",
            extra={"analytics_backend": settings.analytics_backend},
        )
        raise AnalyticsUnavailableError(
            "Activity analytics is temporarily unavailable. Please retry shortly."
        ) from None
    finally:
        if client is not None and hasattr(client, "close"):
            client.close()
    return json.dumps(
        {
            "contract_version": (
                "v2" if settings.analytics_backend == "federated" else "v3"
            ),
            "backend": settings.analytics_backend,
            "scope": "own_activity",
            "reporting_timezone": settings.default_timezone,
            "raw_retention_days": settings.privacy_retention_days,
            "task_cohorts_available": settings.analytics_backend == "federated",
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "grain": grain,
            "rows": rows,
        },
        separators=(",", ":"),
    )
