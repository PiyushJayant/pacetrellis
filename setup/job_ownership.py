"""Select only platform-owned jobs from scoped provider listings before removal."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from productivity_intelligence.resource_names import DispatchInventory, validate_inventory


def _unique(items: list[tuple]) -> dict:
    if len(dict(items)) != len(items):
        raise ValueError("Duplicate field")
    return dict(items)


def owned_jobs(kind: str, scope: str, data: list[dict], env: Mapping[str, str]) -> list[str]:
    validate_inventory(env)
    project, region = env["PROJECT_ID"], env["REGION"]
    if not isinstance(data, list) or kind not in {"run", "scheduler"}:
        raise ValueError("Invalid listing")
    if scope not in {"teardown", "lifecycle", "privacy"}:
        raise ValueError("Unknown job scope")
    targets: dict[str, tuple[str, str, str]] = {}
    if scope in {"teardown", "lifecycle"}:
        for action in ("resume", "suspend"):
            job = f"{env['LIFECYCLE_JOB_PREFIX']}-{action}"
            targets[job] = (job, action, "LIFECYCLE_SA")
    if scope in {"teardown", "privacy"}:
        job = env["PRIVACY_JOB_NAME"]
        targets[job + ("-retention" if kind == "scheduler" else "")] = (
            job, "retention", "PRIVACY_SA",
        )
    if scope == "teardown" and kind == "run":
        job = env["MIGRATION_JOB_NAME"]
        targets[job] = (job, "migrate", "MIGRATION_SA")
    dispatch = DispatchInventory.from_env(env)
    if scope == "teardown" and kind == "scheduler" and dispatch:
        scheduler = dispatch.dispatch_scheduler_name
        targets[scheduler] = (scheduler, "scan", "DISPATCH_SCHEDULER_SA")

    found: list[str] = []
    prefix = f"projects/{project}/locations/{region}/jobs/"
    for row in data:
        if kind == "run":
            name = row["metadata"]["name"]
        else:
            if not row["name"].startswith(prefix):
                raise ValueError("Wrong scheduler scope")
            name = row["name"][len(prefix):]
        if name not in targets:
            continue
        job, action, account = targets[name]
        if kind == "run":
            spec = row["spec"]["template"]["spec"]["template"]["spec"]
            container, = spec["containers"]
            scopes = [v.get("value") for v in container["env"]
                      if v.get("name") == "APPROVED_JOB_SCOPE"]
            valid = (spec["serviceAccountName"] == env[account]
                     and scopes == [f"{project}/{job}/{action}"])
        else:
            http = row["httpTarget"]
            if action == "scan":
                identity = http["oidcToken"]
                worker = dispatch.dispatch_worker_url if dispatch else ""
                valid = (bool(worker) and bool(env[account])
                         and identity["serviceAccountEmail"] == env[account]
                         and identity["audience"] == worker
                         and http["uri"] == worker + "/internal/scan")
            else:
                valid = (http["oauthToken"]["serviceAccountEmail"] == env["SCHEDULER_SA"]
                         and http["uri"] == f"https://run.googleapis.com/v2/{prefix}{job}:run")
            valid = valid and http["httpMethod"] == "POST"
        if not valid or name in found:
            raise ValueError("Job ownership mismatch")
        found.append(name)
    return found


if __name__ == "__main__":
    try:
        listing = json.load(sys.stdin, object_pairs_hook=_unique)
        names = owned_jobs(sys.argv[1], sys.argv[2], listing, os.environ)
        sys.stdout.buffer.write("\n".join(names).encode("ascii"))
    except (KeyError, ValueError, AttributeError, IndexError, TypeError, OSError):
        sys.exit("Job inventory or ownership could not be verified. No jobs selected.")
