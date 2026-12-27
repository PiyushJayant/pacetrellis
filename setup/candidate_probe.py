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
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from http.client import HTTPSConnection
from pathlib import Path
from typing import TextIO
from uuid import UUID
from zoneinfo import ZoneInfo

from pacetrellis.guardrails import (
    APPROVAL_TARGETS,
    BROWSER_ID_LIMIT,
    DESTRUCTIVE_TOOL_ID_ARGUMENT,
    TASK_STATES,
)
from pacetrellis.resource_names import image_names
from setup.cloud_guard import BILLING_GATES, require_cloud_approval
from setup.env_values import probe_max_read_latency_ms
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
            if key not in {
                "SMOKE_ID_TOKEN", "ASSISTANT_INVOKER_TOKEN",
                "STAGING_SMOKE_ID_TOKEN", "STAGING_ASSISTANT_INVOKER_TOKEN",
            }
        },
    ).stdout.strip()


def release_manifest(sha: str) -> tuple[str, list[str]]:
    """Bind the exact approved bytes to the configured project and four named images."""
    project = os.environ["GOOGLE_CLOUD_PROJECT"]
    region, repo = os.environ["REGION"], os.environ["AR_REPO"]
    names = image_names(os.environ)
    if not all(
        re.fullmatch(r"[a-z][a-z0-9-]{1,61}[a-z0-9]", name)
        for name in (project, region, repo)
    ):
        raise ValueError()
    path = ROOT / "release-manifest.txt"
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 4096:
        raise ValueError()
    raw = path.read_bytes()
    # Match deploy.sh byte for byte, including the final LF and no trailing data.
    release, *images, trailer = raw.decode("ascii").split("\n")
    if trailer or release != sha or len(images) != len(names):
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
        and all(
            type(study[k]) is int and 0 < study[k] < BROWSER_ID_LIMIT
            for k in ("task_id", "version")
        )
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
    previous = BROWSER_ID_LIMIT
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


def _goal(row: dict) -> bool:
    if set(row) != {
        "goal_id", "run_id", "version", "outcome", "state", "deadline",
        "done_count", "total", "blocker", "checks_left",
    }:
        return False
    UUID(row["goal_id"])
    if row["run_id"] is not None:
        UUID(row["run_id"])
    return (
        type(row["version"]) is int and 0 < row["version"] < BROWSER_ID_LIMIT
        and isinstance(row["outcome"], str) and 1 <= len(row["outcome"]) <= 500
        and row["state"] in {"active", "completed", "failed", "paused", "cancelled"}
        and datetime.fromisoformat(row["deadline"]).tzinfo is not None
        and type(row["done_count"]) is int and type(row["total"]) is int
        and 0 <= row["done_count"] <= row["total"] <= 32 and row["total"] > 0
        and row["blocker"] in {None, "missing_task", "overdue"}
        and type(row["checks_left"]) is int and 0 <= row["checks_left"] <= 1000
    )


def _approval(row: dict) -> bool:
    keys = {"approval_id", "operation", "ids", "status", "state", "expires_at"}
    if not (keys <= set(row) <= keys | {"targets"}):
        return False
    UUID(row["approval_id"])
    operation, ids = row["operation"], row["ids"]
    field = APPROVAL_TARGETS.get(operation)
    if not (
        field is not None and row["state"] == "pending"
        and datetime.fromisoformat(row["expires_at"]).tzinfo is not None
        and isinstance(ids, list) and 1 <= len(ids) <= 32
        and (field.endswith("_ids") or len(ids) == 1)
        and all(type(i) is int and 0 < i < BROWSER_ID_LIMIT for i in ids)
        and len(ids) == len(set(ids))
        and (row["status"] is None if operation in DESTRUCTIVE_TOOL_ID_ARGUMENT
             else row["status"] in TASK_STATES)
    ):
        return False
    if "targets" in row and row["targets"] is not None:
        targets = row["targets"]
        if not isinstance(targets, list) or len(targets) != len(ids):
            return False
        for item, expected_id in zip(targets, ids, strict=True):
            if (
                not isinstance(item, dict)
                or set(item) != {"id", "title", "kind"}
                or type(item["id"]) is not int
                or item["id"] != expected_id
                or not (item["title"] is None
                        or (isinstance(item["title"], str) and len(item["title"]) <= 180))
                or item["kind"] not in {None, "task", "note", "event"}
            ):
                return False
    return True


def _watch(row: dict) -> bool:
    if set(row) != {"source", "muted", "timezone", "quiet_start", "quiet_end"}:
        return False
    start, end = row["quiet_start"], row["quiet_end"]
    if start is not None or end is not None:
        if start == end or not all(
            isinstance(value, str) and re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value)
            for value in (start, end)
        ):
            return False
    return (
        row["source"] in {"task", "calendar"} and type(row["muted"]) is bool
        and isinstance(row["timezone"], str) and 1 <= len(row["timezone"]) <= 80
        and ZoneInfo(row["timezone"]).key == row["timezone"]
    )


def _unique_fields(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate response field")
    return result


def _shape(path: str, raw: bytes) -> bool:
    if len(raw) > LIMIT or not raw:
        return False
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields)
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
    if key == "tasks":
        return _tasks(rows, data["next_before_id"])
    if key == "goals" and datetime.fromisoformat(data["updated_at"]).tzinfo is None:
        return False
    field, check = {
        "goals": ("goal_id", _goal), "approvals": ("approval_id", _approval),
        "bookings": ("booking_id", _booking), "subscriptions": ("source", _watch),
    }[key]
    return all(check(r) for r in rows) and len({r[field] for r in rows}) == len(rows)


def run_read_checks(result: dict, host: str, token: str, invoker_token: str) -> bool:
    """Collect bounded, redacted checks for an already authorized probe target."""
    for path in PATHS:
        result["failure"] = "transport"
        start = time.monotonic()
        status, raw = _read(host, path, token, invoker_token)
        elapsed = round((time.monotonic() - start) * 1000, 3)
        check = {"path": path, "status": status, "valid": False, "latency_ms": elapsed}
        result["checks"].append(check)
        result["failure"] = "response"
        if status != 200 or not _shape(path, raw):
            return False
        check["valid"] = True
        if elapsed > result["latency_limit_ms"]:
            result["failure"] = "latency"
            return False
    result["failure"] = None
    return True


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
        "latency_limit_ms": None,
        "paths": list(PATHS),
        "checks": [],
        "passed": False,
        "failure": None,
    }
    failure = "gate"
    try:
        result["latency_limit_ms"] = probe_max_read_latency_ms(for_plan=not execute)
        if not execute:
            return result
        require_cloud_approval(os.getenv("GOOGLE_CLOUD_PROJECT", ""), "runtime-probe")
        if any(os.getenv(k) != v for k, v in GATES.items()):
            raise ValueError()
        token = os.environ["SMOKE_ID_TOKEN"]
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,8192}", token):
            raise ValueError()
        invoker_token = os.getenv("ASSISTANT_INVOKER_TOKEN", "")
        if invoker_token == token or not re.fullmatch(r"[A-Za-z0-9_.-]{1,8192}", invoker_token):
            raise ValueError()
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
        if not run_read_checks(result, target[1], token, invoker_token):
            return result
        failure = "candidate_changed"
        if _candidate(sha) != target:
            raise ValueError()
        result["passed"] = True
    except Exception:
        # Provider errors, request values and response bodies never become evidence.
        result["failure"] = result["failure"] or failure
    return result


def _destination(path: Path, default_name: str | None) -> Path:
    """Only a probe's ignored default may be created in the checkout."""
    if (
        ".." in path.parts or path.suffix != ".json" or path.name.startswith(".")
        or ":" in path.name or str(path).startswith(("//", "\\\\"))
    ):
        raise ValueError()
    path = path.absolute()
    if (
        path.parent.resolve(strict=True) != path.parent
        or not path.parent.is_dir() or not os.access(path.parent, os.W_OK)
        or (path.is_relative_to(ROOT) and (not default_name or path != ROOT / default_name))
        or os.path.lexists(path)
    ):
        raise ValueError()
    return path


@contextmanager
def evidence_file(path: Path, default_name: str | None = None) -> Iterator[TextIO]:
    """Reserve one private output before any query and verify the original handle."""
    path = _destination(path, default_name)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags, 0o600), "w", encoding="utf-8", newline="\n") as stream:
        yield stream
        stream.flush()
        if not os.path.samestat(os.fstat(stream.fileno()), path.lstat()):
            raise ValueError("Evidence destination changed during the run")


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
                if args.check_evidence:
                    _destination(args.evidence, default_name)
                    return
                stream = stack.enter_context(evidence_file(args.evidence, default_name))
            except (OSError, ValueError, RuntimeError):
                parser.error("Expected a fresh JSON evidence file outside the checkout "
                             f"or the default {default_name}")
        result = run(args.execute)
        output = json.dumps(result, sort_keys=True, indent=2) + "\n"
        if stream is not None:
            stream.write(output)
    print(output, end="")
    if args.execute and not result["passed"]:
        raise SystemExit(1)


def main() -> None:
    probe_cli(probe, "runtime-probe.json", __doc__)


if __name__ == "__main__":
    main()
