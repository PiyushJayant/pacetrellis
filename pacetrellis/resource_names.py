"""Final resource IDs for one project and region. No provider dependencies."""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass

SERVICE_ID = r"[a-z](?:[a-z0-9-]{0,47}[a-z0-9])?"
RUN_JOB_ID = r"[a-z](?:[a-z0-9-]{0,47}[a-z0-9])?"
SCHEDULER_ID = r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}"
QUEUE_ID = r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}"


def _distinct(kind: str, names: tuple[str, ...], pattern: str) -> None:
    if not all(re.fullmatch(pattern, name) for name in names):
        raise ValueError(f"Invalid {kind} name")
    if len(names) != len(set(names)):
        raise ValueError(f"Overlapping {kind} names")


def service_names(env: Mapping[str, str]) -> dict[str, str]:
    toolbox = env["TOOLBOX_SERVICE_NAME"]
    names = {
        "assistant": env["ASSISTANT_SERVICE_NAME"],
        "toolbox": toolbox,
        "dispatch-toolbox": toolbox + "-dispatch",
    }
    worker = env.get("WORKER_SERVICE_NAME")
    if worker:
        names["worker"] = worker
    _distinct("service", tuple(names.values()), SERVICE_ID)
    return names


def image_names(env: Mapping[str, str]) -> tuple[str, ...]:
    services = service_names(env)
    migration = env["MIGRATION_JOB_NAME"]
    _distinct("Cloud Run job", (migration,), RUN_JOB_ID)
    names = (services["assistant"], services["toolbox"], migration, services["dispatch-toolbox"])
    _distinct("image", names, r"[a-z][a-z0-9-]*")
    return names


@dataclass(frozen=True)
class DispatchInventory:
    dispatch_worker_service_name: str
    dispatch_scheduler_name: str
    dispatch_queue: str
    dispatch_worker_url: str = ""

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> DispatchInventory | None:
        enabled = env.get("ENABLE_WORKFLOW_DISPATCH", "false")
        if enabled not in {"true", "false"}:
            raise ValueError("Invalid ENABLE_WORKFLOW_DISPATCH")
        worker = env.get("WORKER_SERVICE_NAME", "")
        scheduler = env.get("DISPATCH_SCHEDULER_NAME", "")
        queue = env.get("DISPATCH_QUEUE", "")
        if not (worker or scheduler or queue) and enabled == "false":
            return None
        _distinct("dispatch service", (worker,), SERVICE_ID)
        _distinct("dispatch scheduler", (scheduler,), SCHEDULER_ID)
        _distinct("dispatch queue", (queue,), QUEUE_ID)
        return cls(worker, scheduler, queue, env.get("DISPATCH_URL", ""))


def validate_inventory(env: Mapping[str, str]) -> tuple[str, ...]:
    """Validate *derived* names even when execution or scheduling is disabled."""
    images = image_names(env)
    migration = env["MIGRATION_JOB_NAME"]
    prefix, privacy = env["LIFECYCLE_JOB_PREFIX"], env["PRIVACY_JOB_NAME"]
    _distinct("lifecycle prefix", (prefix,), RUN_JOB_ID)
    lifecycle = (prefix + "-resume", prefix + "-suspend")
    _distinct("Cloud Run job", (migration, privacy, *lifecycle), RUN_JOB_ID)
    schedulers: tuple[str, ...] = (*lifecycle, privacy + "-retention")
    dispatch = DispatchInventory.from_env(env)
    if dispatch:
        schedulers += (dispatch.dispatch_scheduler_name,)
    _distinct("scheduler", schedulers, SCHEDULER_ID)
    return images


if __name__ == "__main__":
    try:
        sys.stdout.buffer.write(" ".join(validate_inventory(os.environ)).encode("ascii"))
    except (ValueError, KeyError) as exc:
        sys.exit(f"Invalid release inventory. {exc}")
