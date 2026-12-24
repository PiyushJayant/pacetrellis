"""Staging-only rehearsal of the five protected read probes; never eligible for promotion."""

from __future__ import annotations

import os
import re
from datetime import UTC, datetime

from setup.cloud_guard import BILLING_GATES, require_cloud_approval
from setup.runtime_probe import PATHS, probe_cli, run_read_checks

STAGING_PROBE_VERSION = 1
_PROJECT = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]")
_HOST = re.compile(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*\.run\.app")
_TOKEN = re.compile(r"[A-Za-z0-9_.-]{1,8192}")
GATES = {
    **BILLING_GATES,
    "AUTH_MODE": "identity_platform",
    "APP_MODE": "full",
    "ENVIRONMENT": "staging",
    "COST_PROFILE": "staging",
}


def staging_probe(execute: bool = False) -> dict:
    """Rehearse the five protected reads against a distinct staging identity and target."""
    result: dict = {
        "schema_version": STAGING_PROBE_VERSION,
        "evidence_type": "staging_runtime_probe",
        "environment": "staging",
        "promotion_eligible": False,
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": "execute" if execute else "plan",
        "cloud_accessed": False,
        "cloud_change_performed": False,
        "latency_limit_ms": 2000,
        "paths": list(PATHS),
        "checks": [],
        "passed": False,
        "failure": None,
    }
    if not execute:
        return result
    try:
        project = os.getenv("GOOGLE_CLOUD_PROJECT", "")
        require_cloud_approval(project, "staging-probe")
        if any(os.getenv(k) != v for k, v in GATES.items()):
            raise ValueError()
        staging_project = os.getenv("STAGING_PROJECT", "")
        production_project = os.getenv("PRODUCTION_PROJECT", "")
        if (
            not _PROJECT.fullmatch(project)
            or staging_project != project
            or not _PROJECT.fullmatch(production_project)
            or staging_project == production_project
        ):
            raise ValueError()
        host = os.getenv("STAGING_ASSISTANT_HOST", "")
        production_host = os.getenv("PRODUCTION_ASSISTANT_HOST", "")
        if not all(map(_HOST.fullmatch, (host, production_host))) or host == production_host:
            raise ValueError()
        token = os.environ["STAGING_SMOKE_ID_TOKEN"]
        if not _TOKEN.fullmatch(token):
            raise ValueError()
        invoker_token = os.getenv("STAGING_ASSISTANT_INVOKER_TOKEN", "")
        if not _TOKEN.fullmatch(invoker_token) or invoker_token == token:
            raise ValueError()
        limit = int(os.environ["MONITORING_P95_LATENCY_MS"])
        if not 0 < limit <= 5000:
            raise ValueError()
        result["latency_limit_ms"] = limit
        result["cloud_accessed"] = True
        result["passed"] = run_read_checks(result, host, token, invoker_token)
    except Exception:
        # Provider errors, staging hostnames, tokens and response bodies never become evidence.
        result["failure"] = result["failure"] or "gate"
    return result


def main() -> None:
    probe_cli(staging_probe, "staging-probe.json", __doc__)


if __name__ == "__main__":
    main()
