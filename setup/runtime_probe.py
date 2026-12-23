"""Read-only checks for a pinned assistant candidate. The default is an offline plan."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from contextlib import ExitStack
from datetime import UTC, datetime
from http.client import HTTPSConnection
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

from setup.cloud_guard import BILLING_GATES, require_phase5
from setup.migration_runner import discover_migrations, migration_manifest_sha256

ROOT = Path(__file__).resolve().parents[1]
PROBE_VERSION = 2
RESPONSES = {
    "/api/console/overview": ("goals", 100, {"updated_at"}),
    "/api/approvals": ("approvals", 50, set()),
    "/api/watches": ("subscriptions", 2, set()),
    "/api/bookings": ("bookings", 50, set()),
    "/api/console/tasks": ("tasks", 20, {"next_before_id"}),
}
PATHS = tuple(RESPONSES)
LIMIT = 256 * 1024
GATES = {
    **BILLING_GATES,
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
        env={
            key: value for key, value in os.environ.items()
            if key not in {"SMOKE_ID_TOKEN", "ASSISTANT_INVOKER_TOKEN"}
        },
    ).stdout.strip()


def release_manifest(sha: str) -> tuple[str, list[str]]:
    """Bind the exact approved bytes to the configured project and four named images."""
    project, region, service, repo, toolbox, migration = (
        os.environ[key]
        for key in (
            "GOOGLE_CLOUD_PROJECT", "REGION", "ASSISTANT_SERVICE_NAME",
            "AR_REPO", "TOOLBOX_SERVICE_NAME", "MIGRATION_JOB_NAME",
        )
    )
    names = (service, toolbox, migration, toolbox + "-dispatch")
    if not all(
        re.fullmatch(r"[a-z][a-z0-9-]{1,61}[a-z0-9]", name)
        for name in (project, region, service, repo, toolbox, migration)
    ) or len(set(names)) != len(names):
        raise ValueError()
    path = ROOT / "release-manifest.txt"
    if not path.is_file() or path.stat().st_size > 4096:
        raise ValueError()
    raw = path.read_bytes()
    release, *images = raw.decode("ascii").splitlines()
    if release != sha or len(images) != len(names):
        raise ValueError()
    for name, pinned in zip(names, images, strict=True):
        image = f"{region}-docker.pkg.dev/{project}/{repo}/{name}"
        if not re.fullmatch(re.escape(image) + r"@sha256:[0-9a-f]{64}", pinned):
            raise ValueError()
    return hashlib.sha256(raw).hexdigest(), images


def _candidate(sha: str) -> tuple[str, str, str]:
    """Resolve the tag and immutable digest from the approved project, never a URL argument."""
    checksum, images = release_manifest(sha)
    project = os.environ["GOOGLE_CLOUD_PROJECT"]
    region = os.environ["REGION"]
    service = os.environ["ASSISTANT_SERVICE_NAME"]
    for pinned in images:
        image = pinned.split("@")[0]
        actual = _command(
            "gcloud", "artifacts", "docker", "images", "describe", f"{image}:{sha}",
            f"--project={project}", "--format=value(image_summary.digest)",
        )
        if pinned != f"{image}@{actual}":
            raise ValueError()
    assistant = images[0]
    digest = assistant.split("@")[1]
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
    return revision, url.removeprefix("https://"), checksum


def _read(host: str, path: str, token: str, invoker_token: str = "") -> tuple[int, bytes]:
    # HTTPSConnection makes exactly one request. Never follow a redirect with a bearer token.
    headers = {"Authorization": "Bearer " + token, "Accept": "application/json"}
    if invoker_token:
        headers["X-Serverless-Authorization"] = "Bearer " + invoker_token
    conn = HTTPSConnection(host, timeout=5)
    try:
        conn.request("GET", path, headers=headers)
        response = conn.getresponse()
        if response.status != 200 or response.headers.get_content_type() != "application/json":
            return response.status, b""
        return response.status, response.read(LIMIT + 1)
    finally:
        conn.close()


def _booking(row: dict) -> bool:
    if set(row) != {
        "booking_id", "title", "description", "start", "timezone", "duration_minutes",
        "study", "expires_at", "state", "event_id",
    }:
        return False
    study = row["study"]
    if study is not None and not (
        isinstance(study, dict) and set(study) == {"goal_id", "task_id", "version"}
        and UUID(study["goal_id"])
        and all(type(study[k]) is int and 0 < study[k] < 2**63 for k in ("task_id", "version"))
    ):
        return False
    UUID(row["booking_id"])
    return (
        row["state"] == "pending" and row["event_id"] is None
        and isinstance(row["title"], str) and 0 < len(row["title"].strip())
        and len(row["title"]) <= 180
        and isinstance(row["description"], str) and len(row["description"]) <= 1000
        and type(row["duration_minutes"]) is int and 1 <= row["duration_minutes"] <= 1440
        and all(datetime.fromisoformat(row[k]).tzinfo is not None for k in ("start", "expires_at"))
        and isinstance(row["timezone"], str) and 1 <= len(row["timezone"]) <= 64
        and ZoneInfo(row["timezone"]).key == row["timezone"]
    )


def _tasks(rows: list[dict], cursor: object) -> bool:
    previous = 2**53
    for row in rows:
        if not (
            set(row) == {"task_id", "title", "status"}
            and type(row["task_id"]) is int and 0 < row["task_id"] < previous
            and isinstance(row["title"], str) and 1 <= len(row["title"]) <= 180
            and row["status"] in {"pending", "in_progress"}
        ):
            return False
        previous = row["task_id"]
    return cursor is None or (type(cursor) is int and len(rows) == 20 and cursor == previous)


def _shape(path: str, raw: bytes) -> bool:
    if len(raw) > LIMIT or not raw:
        return False
    data = json.loads(raw)
    key, limit, extra = RESPONSES[path]
    if not isinstance(data, dict) or set(data) != {key} | extra:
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
    if key == "bookings":
        return all(_booking(r) for r in rows)
    if key == "tasks":
        return _tasks(rows, data["next_before_id"])
    return all(
        r["source"] in {"task", "calendar"}
        and type(r["muted"]) is bool
        and isinstance(r["timezone"], str)
        for r in rows
    )


def probe(execute: bool = False) -> dict:
    result: dict = {
        "schema_version": PROBE_VERSION,
        "evidence_type": "runtime_probe",
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": "execute" if execute else "plan",
        "cloud_accessed": False,
        "cloud_change_performed": False,
        "release_sha": "0" * 40,
        "release_manifest_sha256": None,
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
        require_phase5(os.getenv("GOOGLE_CLOUD_PROJECT", ""), "runtime-probe")
        if any(os.getenv(k) != v for k, v in GATES.items()):
            raise ValueError()
        token = os.environ["SMOKE_ID_TOKEN"]
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,8192}", token):
            raise ValueError()
        invoker_token = os.getenv("ASSISTANT_INVOKER_TOKEN", "")
        if invoker_token == token or not re.fullmatch(r"[A-Za-z0-9_.-]{1,8192}", invoker_token):
            raise ValueError()
        limit = int(os.environ["MONITORING_P95_LATENCY_MS"])
        if not 0 < limit <= 5000:
            raise ValueError()
        result["latency_limit_ms"] = limit
        failure = "release"
        sha = _command("git", "rev-parse", "HEAD")
        if (
            not re.fullmatch("[0-9a-f]{40}", sha)
            or sha == "0" * 40
            or os.getenv("GITHUB_SHA", sha) != sha
            or _command("git", "rev-parse", "--show-prefix")
            or _command(
                "git", "--no-optional-locks", "status", "--porcelain=v1",
                "--untracked-files=all", "--ignore-submodules=none",
            )
        ):
            raise ValueError()
        result.update(release_sha=sha, cloud_accessed=True)
        failure = "candidate"
        target = _candidate(sha)
        result["candidate_revision"] = target[0]
        result["release_manifest_sha256"] = target[2]
        for path in PATHS:
            failure = "transport"
            start = time.monotonic()
            status, raw = _read(target[1], path, token, invoker_token)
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


def _destination(path: Path, default_name: str) -> Path:
    """Only the ignored default for this probe may be created in the checkout."""
    if (
        ".." in path.parts or path.suffix != ".json" or path.name.startswith(".")
        or ":" in path.name or str(path).startswith(("//", "\\\\"))
    ):
        raise ValueError()
    path = path.absolute()
    if (
        path.parent.resolve(strict=True) != path.parent
        or not path.parent.is_dir() or not os.access(path.parent, os.W_OK)
        or (path.is_relative_to(ROOT) and path != ROOT / default_name)
        or os.path.lexists(path)
    ):
        raise ValueError()
    return path


def probe_cli(run: Callable[[bool], dict], default_name: str, description: str | None) -> None:
    """Preflight and reserve a fresh evidence file before any provider operation."""
    parser = argparse.ArgumentParser(description=description, allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--execute", action="store_true")
    modes.add_argument("--check-evidence", action="store_true", help="Check output path only")
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    if args.check_evidence and not args.evidence:
        parser.error("--check-evidence requires --evidence")
    with ExitStack() as stack:
        stream = None
        if args.evidence:
            try:
                path = _destination(args.evidence, default_name)
                if args.check_evidence:
                    return
                # Keep the exclusive handle for the whole run. Never reopen a
                # path that another process could have claimed after preflight.
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                stream = stack.enter_context(os.fdopen(os.open(path, flags, 0o600), "w",
                                                       encoding="utf-8", newline="\n"))
            except (OSError, ValueError, RuntimeError):
                parser.error("Expected a fresh JSON evidence file outside the checkout "
                             f"or the default {default_name}")
        result = run(args.execute)
        output = json.dumps(result, sort_keys=True, indent=2) + "\n"
        if stream is not None:
            stream.write(output)
            stream.flush()
            if not os.path.samestat(os.fstat(stream.fileno()), path.lstat()):
                parser.error("Probe evidence destination changed during the run")
    print(output, end="")
    if args.execute and not result["passed"]:
        raise SystemExit(1)


def main() -> None:
    probe_cli(probe, "runtime-probe.json", __doc__)


if __name__ == "__main__":
    main()
