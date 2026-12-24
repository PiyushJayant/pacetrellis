"""Check one independently approved traffic step or recovery plan without cloud access."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Never
from zoneinfo import ZoneInfo

from productivity_intelligence.resource_names import SERVICE_ID, DispatchInventory, service_names
from setup import runtime_release
from setup.candidate_probe import release_manifest
from setup.dr_contract import RESOURCE_ID
from setup.load_inventory import require_cleanup
from setup.load_test import LoadTestContract
from setup.runtime_release import _exact_fields, _require

COMPONENTS = ("assistant", "worker", "toolbox", "dispatch-toolbox", "reporting")
STAGES = (0, 5, 25, 100)
HOUR = timedelta(hours=1)
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,1023}")
_BUILD_FIELDS = {
    "repository", "workflow", "event", "build_action", "conclusion", "run_id", "release_sha",
}
_STAGE_FIELDS = {
    "percent", "traffic", "windows", "release_manifest_sha256", "probe_sha256",
    "restore_sha256", "load_sha256", "load_cleanup_sha256",
}
_LOAD_FIELDS = {
    "status", "samples_attempted", "samples_succeeded", "samples_failed", "error_rate_percent",
    "mean_seconds", "p95_seconds", "p99_seconds", "violations", "contract", "project", "region",
    "reporting_timezone", "start_date", "end_date", "release_sha", "dataset", "procedure",
    "inventory_sha256", "observed_counts",
    "fixture_size_verified", "fixture_events_observed", "elapsed_seconds", "peak_concurrency",
}


def _integer(value: int, minimum: int = 0) -> bool:
    return type(value) is int and value >= minimum


def _number(value: float, ceiling: float = math.inf) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and 0 < value <= ceiling


def _hex(value: str, length: int = 64) -> bool:
    return bool(re.fullmatch(r"[a-f0-9]+", value)) and len(value) == length and int(value, 16) > 0


def _verified_bytes(path: Path, expected: str) -> bytes:
    _require(_hex(expected) and path.is_file() and not path.is_symlink())
    with path.open("rb") as source:
        raw = source.read(65537)
    _require(len(raw) <= 65536 and hashlib.sha256(raw).hexdigest() == expected)
    return raw


def _timestamp(value: str) -> datetime:
    stamp = datetime.fromisoformat(value)
    _require(stamp.tzinfo is not None)
    return stamp


def _record_fields(component: str, kind: str) -> set[str]:
    fields = {"component", "target", "project", "region"}
    fields.update({"ddl_sha256"} if component == "reporting" else {"revision", "image"})
    if kind == "rollout_baseline":
        return fields | _BUILD_FIELDS
    fields.update({"compatible", "baseline_sha256"})
    if kind == "stage":
        return fields | _BUILD_FIELDS | _STAGE_FIELDS
    _require(kind == "rollback")
    if component in ("worker", "dispatch-toolbox"):
        fields.update({"queue_paused", "scheduler_paused", "in_flight"})
    return fields


def _scope(component: str) -> dict:
    env = os.environ
    project, region = env["GOOGLE_CLOUD_PROJECT"], env["REGION"]
    _require(bool(RESOURCE_ID.fullmatch(project) and RESOURCE_ID.fullmatch(region)))
    if component == "reporting":
        dataset, name = env["BIGQUERY_DATASET"], env["BIGQUERY_ANALYTICS_PROCEDURE"]
        _require(bool(IDENTIFIER.fullmatch(dataset) and IDENTIFIER.fullmatch(name)))
        target = f"{project}.{dataset}.{name}"
    else:
        DispatchInventory.from_env(env)
        target = service_names(env)[component]
    return dict(component=component, target=target, project=project, region=region)


def _version(data: dict, scope: dict) -> dict:
    _require(all(data[key] == value for key, value in scope.items()))
    if scope["component"] == "reporting":
        _require(_hex(data["ddl_sha256"]))
        return {"ddl_sha256": data["ddl_sha256"]}
    revision = data["revision"]
    _require(bool(RESOURCE_ID.fullmatch(revision)) and revision.startswith(scope["target"] + "-"))
    # The worker runs the assistant image with a distinct entry point and service identity.
    name = (
        os.environ["ASSISTANT_SERVICE_NAME"] if scope["component"] == "worker" else scope["target"]
    )
    repo = os.environ["AR_REPO"]
    _require(bool(RESOURCE_ID.fullmatch(repo) and re.fullmatch(SERVICE_ID, name)))
    prefix = f"{scope['region']}-docker.pkg.dev/{scope['project']}/{repo}/{name}@sha256:"
    image = data["image"]
    _require(image.startswith(prefix) and _hex(image[len(prefix):]))
    return dict(revision=revision, image=image)


def _build(data: dict) -> None:
    _require(data["repository"] == "PiyushJayant/productivity-intelligence-platform")
    _require(data["workflow"] == ".github/workflows/cloud-validation.yml")
    _require(data["event"] == "workflow_dispatch" and data["conclusion"] == "success")
    _require(data["build_action"] in {"build", "full"})
    _require(_integer(data["run_id"], 1) and _hex(data["release_sha"], 40))


def _load_result(data: dict, scope: dict, sha: str) -> None:
    _require(data["release_sha"] == sha and data["status"] == "pass" and data["violations"] == [])
    _require(data["project"] == scope["project"] and data["region"] == scope["region"])
    _require(data["dataset"] == os.environ["BIGQUERY_DATASET"])
    _require(data["procedure"] == os.environ["BIGQUERY_ANALYTICS_PROCEDURE"])
    _require(data["reporting_timezone"] == os.environ["DEFAULT_TIMEZONE"])
    contract = data["contract"]
    _exact_fields(contract, {
        "concurrency", "samples", "range_days", "query_timeout_seconds", "p95_limit_seconds",
        "p99_limit_seconds", "max_error_rate_percent", "fixture_events", "maximum_bytes_billed",
    })
    for field in ("query_timeout_seconds", "range_days", "maximum_bytes_billed"):
        _require(_integer(contract[field], 1))
    measured_contract = LoadTestContract(**contract)
    measured_contract.validate()
    approved = LoadTestContract.from_env()
    # A passing report under a looser contract cannot authorize this stage.
    _require(measured_contract.query_timeout_seconds <= approved.query_timeout_seconds)
    _require(measured_contract.maximum_bytes_billed <= approved.maximum_bytes_billed)
    _require(measured_contract.max_error_rate_percent <= approved.max_error_rate_percent)
    _require(measured_contract.p95_limit_seconds <= approved.p95_limit_seconds)
    _require(measured_contract.p99_limit_seconds <= approved.p99_limit_seconds)
    start = date.fromisoformat(data["start_date"])
    end = date.fromisoformat(data["end_date"])
    _require((end - start).days + 1 == contract["range_days"])
    measured = _timestamp(data["generated_at"]).astimezone(ZoneInfo(data["reporting_timezone"]))
    # The runner selects the end date before starting the workload, possibly before midnight.
    _require(0 <= (measured.date() - end).days <= 1)
    observed = data["fixture_events_observed"]
    _require(data["fixture_size_verified"] is True and _integer(observed))
    _require(_integer(contract["fixture_events"]))
    _require(observed == contract["fixture_events"] and observed in (1_000_000, 10_000_000))
    total, ok, failed = (data["samples_" + key] for key in ("attempted", "succeeded", "failed"))
    _require(_integer(total) and _integer(ok, 100) and _integer(failed) and total == ok + failed)
    _require(_integer(contract["samples"]) and total == contract["samples"] <= 200)
    peak = data["peak_concurrency"]
    _require(_integer(peak, 5) and _integer(contract["concurrency"]))
    _require(peak <= contract["concurrency"] <= 20)
    _require(_number(data["elapsed_seconds"], 3600) and data["elapsed_seconds"] >= 30)
    rate = failed / total * 100
    for field in (contract["max_error_rate_percent"], data["error_rate_percent"]):
        _require(type(field) in (int, float) and 0 <= field <= 1)
    _require(rate <= contract["max_error_rate_percent"])
    _require(data["error_rate_percent"] == round(rate, 4))
    _require(_number(data["mean_seconds"], data["elapsed_seconds"]))
    # Cumulative successful query time cannot exceed the time available across workers.
    # The load report rounds the mean to four decimal places.
    _require((data["mean_seconds"] - 0.00005) * ok <= peak * data["elapsed_seconds"])
    for percentile, ceiling in (("p95", 5), ("p99", 10)):
        limit = contract[percentile + "_limit_seconds"]
        _require(_number(limit, ceiling) and _number(data[percentile + "_seconds"], limit))
    _require(data["p95_seconds"] <= data["p99_seconds"])
    _require(contract["p95_limit_seconds"] <= contract["p99_limit_seconds"])


def _stage(bundle: Path, data: dict, scope: dict, old: dict, percent: int, now: datetime) -> dict:
    _require(scope["component"] == "assistant" and _integer(percent) and percent in STAGES[1:])
    _require(_integer(data["percent"]) and data["percent"] == percent)
    sha, revision = data["release_sha"], data["revision"]
    checksum, images = release_manifest(sha)
    _require(data["release_manifest_sha256"] == checksum and data["image"] == images[0])
    probe = _verified_bytes(bundle / "probe.json", data["probe_sha256"])
    generated = _timestamp(data["generated_at"])
    _require(runtime_release._probe(probe, revision, sha, now) <= generated)
    restore = _verified_bytes(bundle / "restore.json", data["restore_sha256"])
    _require(runtime_release._restore(restore, sha, now) <= generated)
    load = runtime_release._load(
        _verified_bytes(bundle / "load.json", data["load_sha256"]),
        "analytics_load_test", now, HOUR, 1, _LOAD_FIELDS,
    )
    _load_result(load, scope, sha)
    require_cleanup(
        _verified_bytes(bundle / "cleanup.json", data["load_cleanup_sha256"]),
        load, data["load_sha256"], generated,
    )

    history = STAGES[:STAGES.index(percent)]
    current = history[-1]
    traffic = data["traffic"]
    _require(traffic == {old["revision"]: 100 - current, revision: current})
    _require(all(_integer(value) for value in traffic.values()))
    previous = now - HOUR
    _require(isinstance(data["windows"], list))
    for expected, window in zip(history[1:], data["windows"], strict=True):
        _exact_fields(window, {
            "percent", "started_at", "ended_at", "requests", "errors", "critical_incidents",
            "p95_ms", "p99_ms",
        })
        _require(_integer(window["percent"]) and window["percent"] == expected)
        start, end = _timestamp(window["started_at"]), _timestamp(window["ended_at"])
        _require(previous <= start and start + timedelta(minutes=5) <= end <= generated)
        previous = end
        _require(_integer(window["requests"], 100))
        for field in ("errors", "critical_incidents"):
            _require(_integer(window[field]) and window[field] == 0)
        _require(_number(window["p95_ms"], 2000) and _number(window["p99_ms"], 5000))
        _require(window["p95_ms"] <= window["p99_ms"])
    return dict(
        traffic={old["revision"]: 100 - percent, revision: percent},
        release_manifest_sha256=checksum, baseline_revision=old["revision"],
        baseline_image=old["image"], current_traffic=traffic,
    )


def _rollback(bundle: Path, data: dict, scope: dict, old: dict) -> dict:
    component = scope["component"]
    if component in ("worker", "dispatch-toolbox"):
        _require(data["queue_paused"] is True and data["scheduler_paused"] is True)
        _require(_integer(data["in_flight"]) and data["in_flight"] == 0)
    if component == "reporting":
        sql = _verified_bytes(bundle / "prior.sql", old["ddl_sha256"]).decode()
        # Match the fully qualified target emitted by setup.bigquery_setup. The
        # separately approved bytes, not this prefix check, identify the routine.
        pattern = r"\s*CREATE\s+OR\s+REPLACE\s+PROCEDURE\s+\x60" + re.escape(scope["target"])
        _require(bool(re.match(pattern + r"\x60\s*\(", sql)))
        return {"restore": "prior.sql"}
    return dict(
        traffic={old["revision"]: 100}, keep_paused=component in ("worker", "dispatch-toolbox")
    )


def plan(args: argparse.Namespace, now: datetime) -> dict:
    scope = _scope(args.component)
    base_hash = os.environ["ROLLOUT_BASELINE_SHA256"]
    change_hash = os.environ["ROLLOUT_CHANGE_SHA256"]
    baseline = runtime_release._load(
        _verified_bytes(args.bundle / "baseline.json", base_hash),
        "rollout_baseline", now, timedelta(days=30), 1,
        _record_fields(args.component, "rollout_baseline"),
    )
    change = runtime_release._load(
        _verified_bytes(args.bundle / "change.json", change_hash),
        args.action, now, HOUR, 1, _record_fields(args.component, args.action),
    )
    _require(change["baseline_sha256"] == base_hash and change["compatible"] is True)
    _require(_timestamp(baseline["generated_at"]) <= _timestamp(change["generated_at"]))
    _build(baseline)
    old, candidate = _version(baseline, scope), _version(change, scope)
    version_key = "ddl_sha256" if args.component == "reporting" else "revision"
    _require(old[version_key] != candidate[version_key])
    if args.action == "stage":
        _build(change)
        selected, version = change, candidate
        details = _stage(args.bundle, change, scope, old, args.percent, now)
    else:
        _require(args.action == "rollback" and args.percent is None)
        selected, version = baseline, old
        details = _rollback(args.bundle, change, scope, old)
    _require(args.commit == selected["release_sha"] and args.run_id == selected["run_id"])
    return {
        **scope, **version, **details, "action": args.action,
        "release_sha": args.commit, "run_id": args.run_id,
        "baseline_sha256": base_hash, "change_sha256": change_hash,
        "observed_at": change["generated_at"], "observed": candidate,
        "unchanged": [name for name in COMPONENTS if name != args.component],
    }


def _emit(valid: bool, **details) -> None:
    print(json.dumps({
        "schema_version": 1, "evidence_type": "offline_rollout_plan", "valid": valid,
        "execution_authorized": False, "requires_cloud_approval": True,
        "cloud_accessed": False, "cloud_change_performed": False, **details,
    }, sort_keys=True))


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        _emit(False)
        raise SystemExit(2)


def main() -> None:
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", choices=("stage", "rollback"))
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--component", choices=COMPONENTS, required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--run-id", required=True, type=int)
    parser.add_argument("--percent", type=int, choices=STAGES[1:])
    args = parser.parse_args()
    try:
        result = plan(args, datetime.now(UTC))
    except (ValueError, OSError, TypeError, AttributeError, KeyError, OverflowError, RuntimeError):
        _emit(False)
        raise SystemExit(1) from None
    _emit(True, **result)


if __name__ == "__main__":
    main()
