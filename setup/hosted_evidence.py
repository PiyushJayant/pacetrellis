"""Check GitHub evidence for a supervised staging request before GCP authentication."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pacetrellis.resource_names import image_names
from setup import cloud_guard as guard
from setup import maintainer

REQUIRED_STEPS = {
    "Verify exact checkout",
    "Secret scan",
    "Run regression suite with headless Chrome",
    "Validate deterministic agent evaluation manifest",
    "Audit development, runtime, setup and migration dependencies",
    "Build, check, and audit frontend console",
    "Validate shell scripts and console JavaScript",
    "Parse deployment YAML",
    "Inspect all four local images without running them",
    "Check both Python images and the migration manifest with networking disabled",
    "Publish offline release evidence",
}


def _lookup(run_id: str, *, jobs: bool = False) -> dict[str, Any]:
    if not re.fullmatch("[1-9][0-9]*", run_id) or not os.environ["GH_TOKEN"]:
        raise ValueError()
    path = f"repos/{maintainer.REPOSITORY}/actions/runs/{run_id}"
    if jobs:
        path += "/jobs?filter=latest&per_page=100"
    raw = subprocess.check_output(
        ["gh", "api", "--hostname", "github.com", path],
        env={k: os.environ[k] for k in ("GH_TOKEN", "PATH", "HOME")},
        stderr=subprocess.DEVNULL, timeout=20,
    )
    result = json.loads(raw, object_pairs_hook=guard._unique)
    if not isinstance(result, dict):
        raise ValueError()
    return result


def _check_run(run_id: str, sha: str, *, build: bool) -> None:
    run = _lookup(run_id)
    if (
        type(run["id"]) is not int or str(run["id"]) != run_id
        or run["repository"]["full_name"] != maintainer.REPOSITORY
        or run["head_repository"]["full_name"] != maintainer.REPOSITORY
        or run["head_sha"] != sha or run["head_branch"] != maintainer.RELEASE_BRANCH
        or run["status"] != "completed" or run["conclusion"] != "success"
        or type(run["run_attempt"]) is not int or run["run_attempt"] < 1
    ):
        raise ValueError()
    if build:
        if (
            run["path"] != ".github/workflows/cloud-validation.yml"
            or run["event"] != "workflow_dispatch"
            or run["display_title"] != f"Cloud validation build at {sha}"
        ):
            raise ValueError()
        return
    if (
        run["path"] != ".github/workflows/ci.yml"
        or run["event"] not in ("push", "workflow_dispatch")
        or (run["event"] == "workflow_dispatch" and run["run_attempt"] != 1)
    ):
        raise ValueError()
    jobs = _lookup(run_id, jobs=True)
    job, = jobs["jobs"]
    if (
        jobs["total_count"] != 1 or job["name"] != "test" or job["head_sha"] != sha
        or job["run_id"] != run["id"] or job["run_attempt"] != run["run_attempt"]
        or job["status"] != "completed" or job["conclusion"] != "success"
    ):
        raise ValueError()
    passed = {
        s["name"] for s in job["steps"]
        if s["status"] == "completed" and s["conclusion"] == "success"
    }
    if not REQUIRED_STEPS <= passed:
        raise ValueError()


def _check_manifest(request: dict[str, Any], digest: str) -> None:
    path = guard.ROOT / "release-manifest.txt"
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
        raise ValueError()
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError()
    resources = request["resources"]
    registry = (
        f"{resources['REGION']}-docker.pkg.dev/{resources['GOOGLE_CLOUD_PROJECT']}"
        f"/{resources['AR_REPO']}"
    )
    commit, *images, end = data.decode("ascii").split("\n")
    if commit != request["release"] or end:
        raise ValueError()
    for image, name in zip(images, image_names(resources), strict=True):
        if not re.fullmatch(re.escape(f"{registry}/{name}@sha256:") + "[a-f0-9]{64}", image):
            raise ValueError()


def verify(action: str, build_run_id: str) -> None:
    if os.getenv("GITHUB_ACTIONS") != "true" or action not in {
        "build", "migrate", "deploy", "verify",
    }:
        raise ValueError()
    guard.verify_operation(action, preflight=True)
    raw = guard._reviewed_bytes(os.environ["CLOUD_APPROVAL_SHA256"])
    approval = json.loads(raw, object_pairs_hook=guard._unique)
    if approval["schema"] != maintainer.SCHEMA:
        raise ValueError()
    request = maintainer.load_request(approval)
    sha = os.environ["GITHUB_SHA"]
    if request["release"] != sha or request["action"] != action:
        raise ValueError()
    if action == "build":
        if build_run_id or "build_run_id" in request:
            raise ValueError()
    else:
        if not build_run_id or request["build_run_id"] != build_run_id:
            raise ValueError()
        _check_manifest(request, approval["evidence"]["protected_build"])
        _check_run(build_run_id, sha, build=True)
    _check_run(request["ci_run_id"], sha, build=False)


if __name__ == "__main__":
    try:
        verify(*sys.argv[1:])
    except (OSError, TypeError, ValueError, KeyError, AttributeError, RecursionError,
            RuntimeError, subprocess.SubprocessError):
        sys.exit("Hosted release evidence missing, unsuccessful or out of scope.")
