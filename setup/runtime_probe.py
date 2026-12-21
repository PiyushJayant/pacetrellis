"""Read-only checks for a pinned assistant candidate. The default is an offline plan."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import time
from datetime import UTC, datetime
from http.client import HTTPSConnection
from pathlib import Path
from uuid import UUID

from setup.migration_runner import discover_migrations, migration_manifest_sha256

ROOT = Path(__file__).resolve().parents[1]
PATHS = ("/api/console/overview", "/api/approvals", "/api/watches")
LIMIT = 256 * 1024
GATES = {
    "PHASE5_ACTIVE": "true",
    "ENABLE_BILLABLE_PHASE": "true",
    "BILLING_ACK": "I_ACKNOWLEDGE_GCP_CHARGES",
    "AUTH_MODE": "identity_platform",
    "APP_MODE": "full",
    "ENVIRONMENT": "production",
    "COST_PROFILE": "production",
}


def _command(*args: str) -> str:
    if args[0] == "gcloud":
        args = (shutil.which("gcloud.cmd") or "gcloud", *args[1:])
    return subprocess.run(
        args,
        cwd=ROOT,
        timeout=15,
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env={key: value for key, value in os.environ.items() if key != "SMOKE_ID_TOKEN"},
    ).stdout.strip()


def _candidate(sha: str) -> tuple[str, str, str]:
    """Resolve the tag and immutable digest from the approved project, never a URL argument."""
    project, region, service, repo = (
        os.environ[key]
        for key in ("GOOGLE_CLOUD_PROJECT", "REGION", "ASSISTANT_SERVICE_NAME", "AR_REPO")
    )
    if not all(
        re.fullmatch(r"[a-z][a-z0-9-]{1,61}[a-z0-9]", name)
        for name in (project, region, service, repo)
    ):
        raise ValueError()
    release, assistant, _, _ = (ROOT / "release-manifest.txt").read_text().splitlines()
    image = f"{region}-docker.pkg.dev/{project}/{repo}/{service}"
    if release != sha or not re.fullmatch(re.escape(image) + r"@sha256:[0-9a-f]{64}", assistant):
        raise ValueError()
    digest = _command(
        "gcloud",
        "artifacts",
        "docker",
        "images",
        "describe",
        f"{image}:{sha}",
        f"--project={project}",
        "--format=value(image_summary.digest)",
    )
    if assistant != f"{image}@{digest}":
        raise ValueError()
    scope = (f"--project={project}", f"--region={region}")
    data = json.loads(
        _command("gcloud", "run", "services", "describe", service, *scope, "--format=json")
    )
    (candidate,) = (t for t in data["status"]["traffic"] if t.get("tag") == "candidate")
    revision, url = candidate["revisionName"], candidate["url"]
    if not (
        re.fullmatch(re.escape(service) + r"-[a-z0-9-]+", revision)
        and re.fullmatch(r"https://candidate---[a-z0-9-]+(?:\.[a-z0-9-]+)*\.run\.app", url)
    ):
        raise ValueError()
    actual = _command(
        "gcloud",
        "run",
        "revisions",
        "describe",
        revision,
        *scope,
        "--format=value(status.imageDigest)",
    )
    if actual not in {assistant, digest}:
        raise ValueError()
    return revision, url.removeprefix("https://"), digest


def _read(host: str, path: str, token: str) -> tuple[int, bytes]:
    # HTTPSConnection makes exactly one request. Never follow a redirect with a bearer token.
    conn = HTTPSConnection(host, timeout=5)
    try:
        conn.request(
            "GET", path, headers={"Authorization": "Bearer " + token, "Accept": "application/json"}
        )
        response = conn.getresponse()
        if response.status != 200 or response.headers.get_content_type() != "application/json":
            return response.status, b""
        return response.status, response.read(LIMIT + 1)
    finally:
        conn.close()


def _shape(path: str, raw: bytes) -> bool:
    if len(raw) > LIMIT or not raw:
        return False
    data = json.loads(raw)
    key, limit = dict(
        zip(PATHS, [("goals", 100), ("approvals", 50), ("subscriptions", 2)], strict=True)
    )[path]
    expected = {key, "updated_at"} if key == "goals" else {key}
    if not isinstance(data, dict) or set(data) != expected:
        return False
    rows = data[key]
    if (
        not isinstance(rows, list)
        or len(rows) > limit
        or not all(isinstance(r, dict) for r in rows)
    ):
        return False
    if key == "goals":
        return datetime.fromisoformat(data["updated_at"]).tzinfo is not None and all(
            UUID(r["goal_id"])
            and r["state"] in {"active", "completed", "failed", "paused", "cancelled"}
            and type(r["done_count"]) is int
            and type(r["total"]) is int
            and 0 <= r["done_count"] <= r["total"] <= 32
            and r["total"] > 0
            for r in rows
        )
    if key == "approvals":
        return all(
            UUID(r["approval_id"])
            and r["state"] == "pending"
            and isinstance(r["ids"], list)
            and 1 <= len(r["ids"]) <= 32
            for r in rows
        )
    return all(
        r["source"] in {"task", "calendar"}
        and type(r["muted"]) is bool
        and isinstance(r["timezone"], str)
        for r in rows
    )


def probe(execute: bool = False) -> dict:
    result: dict = {
        "schema_version": 1,
        "evidence_type": "runtime_probe",
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": "execute" if execute else "plan",
        "cloud_accessed": False,
        "cloud_change_performed": False,
        "release_sha": "0" * 40,
        "migration_manifest_sha256": migration_manifest_sha256(discover_migrations(ROOT / "setup")),
        "candidate_revision": "offline-candidate",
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
        if any(os.getenv(k) != v for k, v in GATES.items()):
            raise ValueError()
        token = os.environ["SMOKE_ID_TOKEN"]
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,8192}", token):
            raise ValueError()
        limit = int(os.environ["MONITORING_P95_LATENCY_MS"])
        if not 0 < limit <= 5000:
            raise ValueError()
        result["latency_limit_ms"] = limit
        failure = "release"
        sha = _command("git", "rev-parse", "HEAD")
        if not re.fullmatch("[0-9a-f]{40}", sha):
            raise ValueError()
        result.update(release_sha=sha, cloud_accessed=True)
        failure = "candidate"
        target = _candidate(sha)
        result["candidate_revision"] = target[0]
        for path in PATHS:
            failure = "transport"
            start = time.monotonic()
            status, raw = _read(target[1], path, token)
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
        failure = "candidate_changed"
        if _candidate(sha) != target:
            raise ValueError()
        result["passed"] = True
    except Exception:
        # Provider errors, request values and response bodies never become evidence.
        result["failure"] = failure
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    result = probe(args.execute)
    output = json.dumps(result, sort_keys=True, indent=2) + "\n"
    if args.evidence:
        args.evidence.write_text(output, encoding="utf-8")
    print(output, end="")
    if args.execute and not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
