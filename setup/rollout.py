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

from setup import runtime_release
from setup.dr_contract import RESOURCE_ID
from setup.load_test import LoadTestContract
from setup.runtime_probe import release_manifest
from setup.runtime_release import _require, _unique

COMPONENTS = ("assistant", "worker", "toolbox", "dispatch-toolbox", "reporting")
STAGES = (0, 5, 25, 100)
HOUR = timedelta(hours=1)
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,1023}")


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


def _finite(text: str) -> float:
    value = float(text)
    _require(math.isfinite(value))
    return value


def _timestamp(value: str) -> datetime:
    stamp = datetime.fromisoformat(value)
    _require(stamp.tzinfo is not None)
    return stamp


def _document(path: Path, digest: str, kind: str, now: datetime, age: timedelta) -> dict:
    data = json.loads(
        _verified_bytes(path, digest).decode("utf-8"), object_pairs_hook=_unique,
        parse_float=_finite, parse_constant=_finite,
    )
    _require(isinstance(data, dict) and data["evidence_type"] == kind)
    _require(_integer(data["schema_version"]) and data["schema_version"] == 1)
    _require(now - age <= _timestamp(data["generated_at"]) <= now)
    return data


def _scope(component: str) -> dict:
    env = os.environ
    project, region = env["GOOGLE_CLOUD_PROJECT"], env["REGION"]
    _require(bool(RESOURCE_ID.fullmatch(project) and RESOURCE_ID.fullmatch(region)))
    if component == "reporting":
        dataset, name = env["BIGQUERY_DATASET"], env["BIGQUERY_ANALYTICS_PROCEDURE"]
        _require(bool(IDENTIFIER.fullmatch(dataset) and IDENTIFIER.fullmatch(name)))
        target = f"{project}.{dataset}.{name}"
    else:
        toolbox = env["TOOLBOX_SERVICE_NAME"]
        services = {
            "assistant": env["ASSISTANT_SERVICE_NAME"], "toolbox": toolbox,
            "dispatch-toolbox": toolbox + "-dispatch",
        }
        if component == "worker" or env.get("WORKER_SERVICE_NAME"):
            services["worker"] = env["WORKER_SERVICE_NAME"]
        target = services[component]
        _require(len(set(services.values())) == len(services))
        _require(bool(RESOURCE_ID.fullmatch(target)))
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
    _require(bool(RESOURCE_ID.fullmatch(repo) and RESOURCE_ID.fullmatch(name)))
    prefix = f"{scope['region']}-docker.pkg.dev/{scope['project']}/{repo}/{name}@sha256:"
    image = data["image"]
    _require(image.startswith(prefix) and _hex(image[len(prefix):]))
    return dict(revision=revision, image=image)


def _build(data: dict) -> None:
    _require(data["repository"] == "PiyushJayant/productivity-intelligence-platform")
    _require(data["workflow"] == ".github/workflows/phase5-cloud-validation.yml")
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
    for field in ("query_timeout_seconds", "range_days", "maximum_bytes_billed"):
        _require(_integer(contract[field], 1))
    LoadTestContract(**contract).validate()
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
    # Reuse the same target, migration, age, latency and restore checks as runtime-promote.
    for name in ("probe", "restore"):
        path = bundle / (name + ".json")
        raw = _verified_bytes(path, data[name + "_sha256"])
        json.loads(raw.decode(), object_pairs_hook=_unique, parse_float=_finite,
                   parse_constant=_finite)
        if name == "probe":
            runtime_release._probe(path, revision, sha, now)
        else:
            runtime_release._restore(path, sha, now)
        _require(_verified_bytes(path, data[name + "_sha256"]) == raw)
    load = _document(bundle / "load.json", data["load_sha256"], "analytics_load_test", now, HOUR)
    _load_result(load, scope, sha)

    history = STAGES[:STAGES.index(percent)]
    current = history[-1]
    traffic = data["traffic"]
    _require(traffic == {old["revision"]: 100 - current, revision: current})
    _require(all(_integer(value) for value in traffic.values()))
    generated = _timestamp(data["generated_at"])
    previous = now - HOUR
    _require(isinstance(data["windows"], list))
    for expected, window in zip(history[1:], data["windows"], strict=True):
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
    baseline = _document(
        args.bundle / "baseline.json", base_hash, "rollout_baseline", now, timedelta(days=30)
    )
    change = _document(args.bundle / "change.json", change_hash, args.action, now, HOUR)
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
        "execution_authorized": False, "requires_phase5_approval": True,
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
