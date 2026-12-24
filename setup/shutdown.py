"""Strict local filters for release and shutdown readbacks. No provider commands."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

RESOURCE = r"[a-z][a-z0-9-]{0,61}[a-z0-9]"
JOB = r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}"
UPTIME = "Productivity Intelligence hosted liveness"


class ShutdownError(ValueError):
    """A safe diagnostic for the operator. Never include raw resource JSON."""


def require(condition: bool, message: str = "Invalid shutdown inventory") -> None:
    if not condition:
        raise ShutdownError(message)


def decode(data: bytes) -> Any:
    def unique(items: list[tuple[str, Any]]) -> dict:
        result: dict = {}
        for key, value in items:
            require(key not in result, "Duplicate JSON field")
            result[key] = value
        return result

    def invalid(_: str) -> None:
        raise ShutdownError("Invalid JSON number")

    return json.loads(data, object_pairs_hook=unique, parse_constant=invalid)


def rows(data: Any) -> list[dict]:
    require(isinstance(data, list) and all(isinstance(row, dict) for row in data))
    return data


def valid_name(name: str, pattern: str = RESOURCE) -> str:
    require(bool(re.fullmatch(pattern, name)), "Invalid shutdown resource name")
    return name


def inventory(data: Any, env: dict) -> None:
    region = env["REGION"]
    require(region == env["ALLOYDB_REGION"], "AlloyDB region mismatch")
    valid_name(env["GOOGLE_CLOUD_PROJECT"])
    valid_name(region)
    for key in ("ALLOYDB_CLUSTER", "ALLOYDB_INSTANCE", "ALLOYDB_READ_POOL",
                "LIFECYCLE_JOB_NAME", "PRIVACY_JOB_NAME", "MIGRATION_JOB_NAME"):
        valid_name(env[key])
    require(env["ENABLE_ALLOYDB_READ_POOL"] in {"true", "false"})
    require(env.get("ENABLE_WORKFLOW_DISPATCH", "false") in {"true", "false"})
    require(bool(re.fullmatch("[1-9][0-9]{0,4}", env["ALLOYDB_STATE_TIMEOUT_SECONDS"])))
    assistant, toolbox = env["ASSISTANT_SERVICE_NAME"], env["TOOLBOX_SERVICE_NAME"]
    worker = env.get("WORKER_SERVICE_NAME", "")
    scheduler = env.get("DISPATCH_SCHEDULER_NAME", "")
    queue = env.get("DISPATCH_QUEUE", "")
    services = [valid_name(assistant), valid_name(toolbox)]
    if worker or scheduler or queue or env.get("ENABLE_WORKFLOW_DISPATCH") == "true":
        services.extend([valid_name(worker), valid_name(toolbox + "-dispatch")])
        valid_name(scheduler, JOB)
        valid_name(queue, JOB)
        require(scheduler not in {env["LIFECYCLE_JOB_NAME"] + "-resume",
                                  env["LIFECYCLE_JOB_NAME"] + "-suspend",
                                  env["PRIVACY_JOB_NAME"] + "-retention"})
    require(len(services) == len(set(services)), "Service identities overlap")
    found: set[str] = set()
    for row in rows(data):
        name = valid_name(row["metadata"]["name"])
        require(name not in found)
        found.add(name)
        if name == toolbox + "-dispatch":
            require(bool(worker), "Dispatch Toolbox found without a worker configuration")
        for container in row.get("spec", {}).get("template", {}).get("spec", {}).get(
            "containers", []
        ):
            if "productivity_intelligence.dispatch:app" in container.get("args", []):
                require(name == worker, "Unconfigured dispatch worker detected")
    require(set(services) <= found, "Configured Cloud Run services missing from inventory")


def triggers(data: Any, kind: str, targets: list[str], env: dict) -> list[str]:
    collection, active = ("jobs", "ENABLED") if kind == "scheduler" else ("queues", "RUNNING")
    expected = env.get("DISPATCH_SCHEDULER_NAME" if kind == "scheduler" else "DISPATCH_QUEUE")
    prefix = f"projects/{env['GOOGLE_CLOUD_PROJECT']}/locations/{env['REGION']}/{collection}/"
    states: dict[str, str] = {}
    for row in rows(data):
        require(row["name"].startswith(prefix), "Trigger scope mismatch")
        name = valid_name(row["name"][len(prefix):], JOB)
        require(name not in states)
        states[name] = row["state"]
    require(not expected or expected in states, "Configured dispatch trigger not found")
    for name in targets:
        if name in states:
            require(states[name] in (active, "PAUSED"), "Unknown trigger state")
    return [name for name in targets if states.get(name) == active]


def public_members(data: dict) -> list[str]:
    require(isinstance(data, dict) and ("bindings" in data or bool(data.get("etag"))))
    result = set()
    for binding in rows(data.get("bindings", [])):
        members = binding["members"]
        require(isinstance(members, list) and all(isinstance(m, str) for m in members))
        public = set(members) & {"allUsers", "allAuthenticatedUsers"}
        if public:
            require(binding["role"] == "roles/run.invoker" and "condition" not in binding,
                    "Unexpected public IAM grant. Review service IAM before retrying")
            result.update(public)
    return sorted(result)


def service(data: dict, name: str) -> list[str]:
    metadata = data["metadata"]
    require(metadata["name"] == name, "Service scope mismatch")
    annotations = metadata.get("annotations", {})
    minimum = annotations.get("run.googleapis.com/minScale", "0")
    disabled = annotations.get("run.googleapis.com/invoker-iam-disabled", "false")
    require(disabled in ("true", "false") and bool(re.fullmatch("[0-9]+", minimum)))
    require(annotations.get("run.googleapis.com/scalingMode", "automatic") == "automatic",
            "Manual scaling requires independent review")
    updates = []
    if disabled == "true":
        updates.append("--invoker-iam-check")
    if int(minimum):
        updates.append("--min=0")
    return updates


def traffic_state(
    data: dict, name: str, *, ready: bool = True,
) -> tuple[dict[str, int], dict[str, str]]:
    """Check a single reconciled service snapshot including zero-percent tagged routes."""
    metadata, status = data["metadata"], data["status"]
    require(metadata["name"] == name, "Service scope mismatch")
    generation = str(metadata["generation"])
    require(bool(re.fullmatch("[1-9][0-9]*", generation))
            and str(status["observedGeneration"]) == generation, "Stale service generation")
    if ready:
        conditions = [row["status"] for row in rows(status["conditions"])
                      if row["type"] == "Ready"]
        require(conditions == ["True"], "Service readiness not verified")
    split: dict[str, int] = {}
    tags: dict[str, str] = {}
    for route in rows(status["traffic"]):
        revision = valid_name(route["revisionName"])
        require(revision.startswith(name + "-"), "Unexpected serving revision")
        percent = route.get("percent", 0)
        require(type(percent) is int and 0 <= percent <= 100, "Invalid traffic weight")
        require(not percent or not split.get(revision), "Ambiguous traffic split")
        split[revision] = split.get(revision, 0) + percent
        if "tag" in route:
            tag = valid_name(route["tag"], r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
            require(tag not in tags, "Duplicate traffic tag")
            tags[tag] = revision
    require(sum(split.values()) == 100, "Incomplete traffic inventory")
    return split, tags


def assistant_target(data: dict, name: str, mode: str) -> str:
    # An unhealthy candidate must not prevent recovery of the approved rollback revision.
    split, tags = traffic_state(data, name, ready=mode != "rollback")
    if mode == "baseline":
        require("--invoker-iam-check" not in service(data, name), "Invoker IAM check disabled")
        live = [rev for rev, weight in split.items() if weight == 100]
        require(len(live) == 1, "Expected one serving baseline")
        return live[0]
    revision = tags["rollback"]
    require(revision != tags.get("candidate"), "Candidate cannot be the rollback target")
    if mode == "rolled-back":
        require(split[revision] == 100, "Rollback traffic not verified")
    return revision


def revisions(data: dict, name: str) -> list[str]:
    require(not service(data, name), "Service minimum or invoker IAM check not reconciled")
    # A failed service can still be drained. Require a complete, current route inventory.
    split, _ = traffic_state(data, name, ready=False)
    return sorted(split)


def revision(data: dict, name: str, expected: str, worker: str) -> None:
    metadata = data["metadata"]
    require(metadata["name"] == expected and
            metadata["labels"]["serving.knative.dev/service"] == name,
            "Revision scope mismatch")
    require(metadata.get("annotations", {}).get("autoscaling.knative.dev/minScale", "0") == "0",
            "Revision minimum remains positive. Review the immutable revision")
    if name == worker:
        containers = rows(data["spec"]["containers"])
        require(bool(containers), "Worker container inventory missing")
        for container in containers:
            for setting in rows(container.get("env", [])):
                if setting["name"] == "ENABLE_WORKFLOW_DISPATCH":
                    require(setting.get("value") == "false",
                            "Disable dispatch on every routed worker revision first")


def uptime_checks(data: Any, project: str) -> list[str]:
    result = []
    for check in rows(data):
        if check["displayName"] == UPTIME:
            match = re.fullmatch(
                rf"projects/{re.escape(project)}/uptimeCheckConfigs/({JOB})", check["name"]
            )
            require(match is not None, "Uptime check scope mismatch")
            if match:
                result.append(match[1])
    return result


def check_executions(data: Any, env: dict) -> None:
    jobs = {env["PRIVACY_JOB_NAME"], env["MIGRATION_JOB_NAME"],
            env["LIFECYCLE_JOB_NAME"] + "-resume", env["LIFECYCLE_JOB_NAME"] + "-suspend"}
    for execution in rows(data):
        if execution["metadata"]["labels"]["run.googleapis.com/job"] in jobs:
            require(bool(execution["status"].get("completionTime")), "An execution is still active")


def instances(data: Any, env: dict, verify: bool) -> list[str]:
    prefix = (f"projects/{env['GOOGLE_CLOUD_PROJECT']}/locations/{env['REGION']}/"
              f"clusters/{env['ALLOYDB_CLUSTER']}/instances/")
    primary, pool = env["ALLOYDB_INSTANCE"], env["ALLOYDB_READ_POOL"]
    actions = {}
    for instance in rows(data):
        require(instance["name"].startswith(prefix), "AlloyDB scope mismatch")
        name = instance["name"][len(prefix):]
        require(name in (primary, pool) and name not in actions, "Unexpected AlloyDB instance")
        state, policy = instance["state"], instance["activationPolicy"]
        require(policy in ("ALWAYS", "NEVER") and isinstance(state, str) and bool(state))
        actions[name] = "update" if policy != "NEVER" else "wait" if state != "STOPPED" else "ok"
    require(primary in actions, "Missing primary instance")
    require(env["ENABLE_ALLOYDB_READ_POOL"] == "false" or (pool != primary and pool in actions),
            "Configured read pool missing")
    if verify:
        require(set(actions.values()) == {"ok"}, "AlloyDB did not reach STOPPED and NEVER")
        return []
    return [f"{name} {actions[name]}" for name in sorted(actions, key=lambda n: n == primary)]


def drain(env: dict, worker_revisions: list[str], now: datetime) -> None:
    expected = env.get("SHUTDOWN_DRAIN_SHA256", "")
    require(bool(re.fullmatch("[a-f0-9]{64}", expected)),
            "Missing trusted shutdown drain evidence digest")
    with Path(env["SHUTDOWN_DRAIN_PATH"]).open("rb") as stream:
        raw = stream.read(16385)
    require(len(raw) <= 16384 and hashlib.sha256(raw).hexdigest() == expected,
            "Shutdown drain evidence digest mismatch")
    data = decode(raw)
    when = data.pop("observed_at")
    require(when.endswith("Z") and timedelta(0) <= now - datetime.fromisoformat(when)
            <= timedelta(minutes=10), "Shutdown evidence must be fresh and UTC")
    required = {
        "schema_version": 1, "project": env["GOOGLE_CLOUD_PROJECT"], "region": env["REGION"],
        "scheduler": env["DISPATCH_SCHEDULER_NAME"], "queue": env["DISPATCH_QUEUE"],
        "worker": env["WORKER_SERVICE_NAME"], "worker_revisions": worker_revisions,
        "dispatch_toolbox": env["TOOLBOX_SERVICE_NAME"] + "-dispatch",
        "scheduler_paused": True, "queue_paused": True, "dispatch_disabled": True,
        "in_flight": 0, "active_writes": 0, "leases_reconciled": True,
    }
    require(bool(worker_revisions) and
            json.dumps(data, sort_keys=True) == json.dumps(required, sort_keys=True),
            "Drain evidence does not match this shutdown or work remains")


def main(command: str, *args: str) -> None:
    env = dict(os.environ)
    if command == "drain":
        drain(env, list(args), datetime.now(UTC))
        return
    data = decode(sys.stdin.buffer.read())
    result: list[str] = []
    if command == "inventory":
        inventory(data, env)
    elif command in ("scheduler", "queue"):
        result = triggers(data, command, list(args), env)
    elif command == "iam":
        result = public_members(data)
    elif command == "service":
        result = service(data, args[0])
    elif command in ("baseline", "rollback", "rolled-back"):
        result = [assistant_target(data, args[0], command)]
    elif command == "revisions":
        result = revisions(data, args[0])
    elif command == "revision":
        revision(data, args[0], args[1], env.get("WORKER_SERVICE_NAME", ""))
    elif command == "uptime":
        result = uptime_checks(data, env["GOOGLE_CLOUD_PROJECT"])
    elif command == "executions":
        check_executions(data, env)
    elif command == "instances":
        result = instances(data, env, args == ("verify",))
    else:
        raise ShutdownError("Unknown shutdown filter")
    # Git Bash consumes these values as individual shell arguments on Windows.
    for item in result:
        sys.stdout.buffer.write(item.encode("ascii") + b"\n")


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except ShutdownError as error:
        sys.exit(f"Readback blocked. {error}.")
    except (OSError, KeyError, IndexError, TypeError, ValueError, AttributeError, RecursionError):
        sys.exit("Readback blocked. Missing or malformed inventory or evidence.")
