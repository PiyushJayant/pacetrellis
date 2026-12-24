"""Validate submitted candidate and measured restore evidence without accessing the cloud."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Never

from setup.candidate_probe import PATHS, PROBE_VERSION, release_manifest
from setup.dr_contract import RESOURCE_ID
from setup.env_values import probe_max_read_latency_ms
from setup.migration_runner import discover_migrations, migration_manifest_sha256


def _require(condition: bool) -> None:
    if not condition:
        raise ValueError("Evidence rejected")


def _exact_fields(data: object, expected: set[str]) -> None:
    """Only the documented fields for this evidence version may enter the gate."""
    _require(isinstance(data, dict) and set(data) == expected)


def _unique(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    _require(len(result) == len(pairs))
    return result


def _finite(text: str) -> float:
    value = float(text)
    _require(math.isfinite(value))
    return value


def _load(
    source: Path | bytes, kind: str, now: datetime, age: timedelta, version: int, fields: set[str],
) -> dict:
    # Staged deployments supply the exact bytes whose digest was independently verified.
    if isinstance(source, Path):
        _require(source.is_file() and not source.is_symlink())
        with source.open("rb") as stream:
            source = stream.read(65537)
    _require(len(source) <= 65536)
    data = json.loads(
        source.decode("utf-8"), object_pairs_hook=_unique,
        parse_float=_finite, parse_constant=_finite,
    )
    _exact_fields(data, {"schema_version", "evidence_type", "generated_at"} | fields)
    _require(data["evidence_type"] == kind)
    _require(type(data["schema_version"]) is int and data["schema_version"] == version)
    generated = datetime.fromisoformat(data["generated_at"])
    _require(generated.tzinfo is not None and now - age <= generated <= now)
    return data


def _probe(path: Path | bytes, revision: str, commit: str, now: datetime) -> datetime:
    data = _load(path, "runtime_probe", now, timedelta(hours=1), PROBE_VERSION, {
        "mode", "cloud_accessed", "cloud_change_performed", "release_sha",
        "release_manifest_sha256", "migration_manifest_sha256", "candidate_revision",
        "latency_limit_ms", "paths", "checks", "passed", "failure",
    })
    _require(RESOURCE_ID.fullmatch(revision) is not None and revision != "offline-candidate")
    _require(revision.startswith(os.environ["ASSISTANT_SERVICE_NAME"] + "-"))
    _require(re.fullmatch("[a-f0-9]{40}", commit) is not None and commit != "0" * 40)
    _require(data["candidate_revision"] == revision and data["release_sha"] == commit)
    checksum, _ = release_manifest(commit)
    _require(data["release_manifest_sha256"] == checksum)
    manifest = migration_manifest_sha256(discover_migrations(Path(__file__).resolve().parent))
    _require(data["migration_manifest_sha256"] == manifest)
    _require(data["mode"] == "execute" and data["cloud_accessed"] is True)
    _require(data["cloud_change_performed"] is False)
    _require(data["passed"] is True and data["failure"] is None)
    limit = data["latency_limit_ms"]
    ceiling = probe_max_read_latency_ms()
    _require(type(limit) is int and 0 < limit <= ceiling)
    _require(data["paths"] == list(PATHS) and isinstance(data["checks"], list))
    for expected, check in zip(PATHS, data["checks"], strict=True):
        _exact_fields(check, {"path", "valid", "status", "latency_ms"})
        _require(check["path"] == expected and check["valid"] is True)
        _require(type(check["status"]) is int and check["status"] == 200)
        elapsed = check["latency_ms"]
        _require(type(elapsed) in (int, float) and math.isfinite(elapsed) and 0 <= elapsed <= limit)
    return datetime.fromisoformat(data["generated_at"])


def _restore(path: Path | bytes, commit: str, now: datetime) -> datetime:
    data = _load(path, "disaster_recovery_result", now, timedelta(days=30), 2, {
        "release_sha", "project", "region", "source_cluster", "source_instance",
        "restore_cluster", "restore_instance", "operation", "operation_id",
        "measured_rto_seconds", "measured_rpo_seconds", "recovery_verified",
        "status", "violations", "targets",
    })
    _exact_fields(data["targets"], {"rto_seconds", "rpo_seconds"})
    _require(data["release_sha"] == commit)
    for field, setting in (
        ("project", "GOOGLE_CLOUD_PROJECT"),
        ("region", "REGION"),
        ("source_cluster", "ALLOYDB_CLUSTER"),
        ("source_instance", "ALLOYDB_INSTANCE"),
        ("restore_cluster", "DR_RESTORE_CLUSTER"),
        ("restore_instance", "DR_RESTORE_INSTANCE"),
    ):
        expected = os.environ[setting]
        _require(RESOURCE_ID.fullmatch(expected) is not None and data[field] == expected)
    _require(data["source_cluster"] != data["restore_cluster"])
    _require(data["restore_cluster"].endswith("-dr-restore"))
    _require(data["operation"] == "pitr_restore" and data["recovery_verified"] is True)
    _require(isinstance(data["operation_id"], str) and bool(data["operation_id"].strip()))
    _require(data["status"] == "pass" and data["violations"] == [])
    for name, minimum, maximum in (("rto", 1, 900), ("rpo", 0, 300)):
        target = data["targets"][name + "_seconds"]
        observed = data["measured_" + name + "_seconds"]
        ceiling = min(maximum, int(os.getenv(f"DR_{name.upper()}_TARGET_SECONDS", str(maximum))))
        _require(type(target) is int and minimum <= target <= ceiling)
        _require(type(observed) is int and 0 <= observed <= target)
    return datetime.fromisoformat(data["generated_at"])


def _report(failure: str | None) -> None:
    print(
        json.dumps(
            {
                "schema_version": 1,
                "evidence_type": "runtime_release_gate",
                "passed": failure is None,
                "failure": failure,
                "cloud_accessed": False,
                "cloud_change_performed": False,
            },
            sort_keys=True,
        )
    )
    if failure:
        raise SystemExit(1)


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        # argparse would otherwise echo untrusted command-line arguments.
        _report("arguments")
        raise SystemExit(2)


def main() -> None:
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--probe", type=Path, required=True)
    parser.add_argument("--restore", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--commit", required=True)
    args = parser.parse_args()
    now = datetime.now(UTC)
    failure = "probe"
    try:
        _probe(args.probe, args.revision, args.commit, now)
        failure = "restore"
        _restore(args.restore, args.commit, now)
    except (ValueError, OSError, TypeError, KeyError, OverflowError, RuntimeError):
        _report(failure)
    _report(None)


if __name__ == "__main__":
    main()
