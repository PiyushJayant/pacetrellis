"""Staging-only rehearsal of the five protected read probes; never eligible for promotion."""

from __future__ import annotations

import argparse
import json
import os
import re
import time
from datetime import UTC, datetime
from pathlib import Path

from setup.cloud_guard import BILLING_GATES, require_phase5
from setup.runtime_probe import PATHS, _read, _shape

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
    failure = "gate"
    try:
        project = os.getenv("GOOGLE_CLOUD_PROJECT", "")
        require_phase5(project, "staging-probe")
        if any(os.getenv(k) != v for k, v in GATES.items()):
            raise ValueError()
        staging_project = os.getenv("STAGING_PROJECT", "")
        production_project = os.getenv("PRODUCTION_PROJECT", "")
        if (
            not _PROJECT.fullmatch(project)
            or staging_project != project
            or (production_project and staging_project == production_project)
        ):
            raise ValueError()
        host = os.getenv("STAGING_ASSISTANT_HOST", "")
        production_host = os.getenv("PRODUCTION_ASSISTANT_HOST", "")
        if not _HOST.fullmatch(host) or (production_host and host == production_host):
            raise ValueError()
        token = os.environ["STAGING_SMOKE_ID_TOKEN"]
        if not _TOKEN.fullmatch(token):
            raise ValueError()
        invoker_token = os.getenv("STAGING_ASSISTANT_INVOKER_TOKEN", "")
        if invoker_token and not _TOKEN.fullmatch(invoker_token):
            raise ValueError()
        limit = int(os.environ["MONITORING_P95_LATENCY_MS"])
        if not 0 < limit <= 5000:
            raise ValueError()
        result["latency_limit_ms"] = limit
        result["cloud_accessed"] = True
        for path in PATHS:
            failure = "transport"
            start = time.monotonic()
            status, raw = _read(host, path, token, invoker_token)
            elapsed = round((time.monotonic() - start) * 1000, 3)
            check = {"path": path, "status": status, "valid": False, "latency_ms": elapsed}
            result["checks"].append(check)
            failure = "response"
            if status != 200 or not _shape(path, raw):
                raise ValueError()
            check["valid"] = True
            failure = "latency"
            if elapsed > limit:
                raise ValueError()
        result["passed"] = True
    except Exception:
        # Provider errors, staging hostnames, tokens and response bodies never become evidence.
        result["failure"] = failure
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    result = staging_probe(args.execute)
    output = json.dumps(result, sort_keys=True, indent=2) + "\n"
    if args.evidence:
        args.evidence.write_text(output, encoding="utf-8")
    print(output, end="")
    if args.execute and not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
