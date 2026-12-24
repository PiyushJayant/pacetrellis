"""Bind a reviewed stage to the currently serving Cloud Run split. No traffic writes."""

from __future__ import annotations

import argparse
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from setup import candidate_probe, rollout, shutdown
from setup.cloud_guard import require_cloud_approval
from setup.runtime_release import _require


def verify_stage(args: argparse.Namespace, now: datetime) -> str:
    """The protected change pins the prior split. Recheck both revisions at every step."""
    stage = rollout.plan(args, now)
    baseline, candidate = stage["baseline_revision"], stage["revision"]
    _require(args.revision == candidate)
    scope = ("--project=" + stage["project"], "--region=" + stage["region"])
    for revision, image in ((baseline, stage["baseline_image"]), (candidate, stage["image"])):
        actual = candidate_probe._command(
            "gcloud", "run", "revisions", "describe", revision, *scope,
            "--format=value(status.imageDigest)",
        )
        _require(actual in (image, image.split("@")[1]))
    response = candidate_probe._command(
        "gcloud", "run", "services", "describe", stage["target"], *scope, "--format=json",
    )
    service = shutdown.decode(response.encode())
    split, tags = shutdown.traffic_state(service, stage["target"])
    _require("--invoker-iam-check" not in shutdown.service(service, stage["target"]))
    policy = candidate_probe._command(
        "gcloud", "run", "services", "get-iam-policy", stage["target"], *scope, "--format=json",
    )
    _require(not shutdown.public_members(shutdown.decode(policy.encode())))
    expected_tags = {"candidate": candidate, "rollback": baseline}
    if not args.post and args.percent == 5 and "rollback" not in tags:
        del expected_tags["rollback"]
    _require(tags == expected_tags)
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
    require_cloud_approval(os.getenv("GOOGLE_CLOUD_PROJECT", ""), "runtime-promote")
    try:
        if os.getenv("CLOUD_OPERATION_TARGET") != f"{args.run_id}/{args.percent}":
            raise ValueError()
        if any(os.getenv(k) != v for k, v in candidate_probe.GATES.items()):
            raise ValueError()
        print(verify_stage(args, datetime.now(UTC)))
    except (
        ValueError, OSError, TypeError, AttributeError, KeyError, OverflowError,
        RuntimeError, subprocess.SubprocessError,
    ):
        raise SystemExit("Unverified release or traffic. Stop and reconcile.") from None


if __name__ == "__main__":
    main()
