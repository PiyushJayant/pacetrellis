"""Bind a reviewed stage to the currently serving Cloud Run split. No traffic writes."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from setup import rollout, runtime_probe
from setup.cloud_guard import require_phase5
from setup.runtime_release import _require, _unique


def verify_stage(args: argparse.Namespace, now: datetime) -> str:
    """The protected change pins the prior split. Recheck both revisions at every step."""
    stage = rollout.plan(args, now)
    baseline, candidate = stage["baseline_revision"], stage["revision"]
    _require(args.revision == candidate)
    scope = ("--project=" + stage["project"], "--region=" + stage["region"])
    for revision, image in ((baseline, stage["baseline_image"]), (candidate, stage["image"])):
        actual = runtime_probe._command(
            "gcloud", "run", "revisions", "describe", revision, *scope,
            "--format=value(status.imageDigest)",
        )
        _require(actual in (image, image.split("@")[1]))
    response = runtime_probe._command(
        "gcloud", "run", "services", "describe", stage["target"], *scope, "--format=json",
    )
    service = json.loads(response, object_pairs_hook=_unique)
    status = service["status"]
    _require(service["metadata"]["name"] == stage["target"])
    _require(service["metadata"]["generation"] == status["observedGeneration"])
    ready, = (item for item in status["conditions"] if item["type"] == "Ready")
    _require(ready["status"] == "True")
    split = {baseline: 0, candidate: 0}
    tags: dict[str, str] = {}
    for item in status["traffic"]:
        percent = item.get("percent", 0)
        _require(type(percent) is int and 0 <= percent <= 100)
        revision = item["revisionName"]
        if percent:
            _require(revision in split and split[revision] == 0)
            split[revision] = percent
        tag = item.get("tag")
        if tag in ("candidate", "rollback"):
            _require(tag not in tags)
            tags[tag] = revision
    _require(tags.get("candidate") == candidate)
    if args.post or args.percent != 5:
        _require(tags.get("rollback") == baseline)
    _require(split == stage["traffic" if args.post else "current_traffic"])
    return str(baseline)


def main() -> None:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--run-id", type=int, required=True)
    parser.add_argument("--percent", type=int, choices=rollout.STAGES[1:], required=True)
    parser.add_argument("--post", action="store_true")
    args = parser.parse_args()
    args.component = "assistant"
    args.action = "stage"
    require_phase5(os.getenv("GOOGLE_CLOUD_PROJECT", ""), "runtime-promote")
    try:
        if os.getenv("PHASE5_TARGET") != f"{args.run_id}/{args.percent}":
            raise ValueError()
        if any(os.getenv(k) != v for k, v in runtime_probe.GATES.items()):
            raise ValueError()
        print(verify_stage(args, datetime.now(UTC)))
    except (
        ValueError, OSError, TypeError, AttributeError, KeyError, OverflowError,
        RuntimeError, subprocess.SubprocessError,
    ):
        raise SystemExit("Unverified release or traffic. Stop and reconcile.") from None


if __name__ == "__main__":
    main()
