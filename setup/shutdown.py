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

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pacetrellis.resource_names import (
    QUEUE_ID,
    SCHEDULER_ID,
    SERVICE_ID,
    validate_inventory,
)
from setup.monitoring_spec import UPTIME_NAMES

RESOURCE = r"[a-z][a-z0-9-]{0,61}[a-z0-9]"
UPTIME_ID = r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}"
ASSISTANT_HOST = r"[a-z0-9-]+(?:\.[a-z0-9-]+)*\.run\.app"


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


def service_inventory(data: Any, env: dict) -> dict[str, dict]:
    """Reconcile known deployments without claiming unrelated services by prefix."""
    assistant, toolbox = env["ASSISTANT_SERVICE_NAME"], env["TOOLBOX_SERVICE_NAME"]
    worker = env.get("WORKER_SERVICE_NAME", "")
    dispatch = toolbox + "-dispatch" if worker else ""
    previous = {
        "productivity-intelligence": assistant,
        "productivity-toolbox": toolbox,
        "productivity-toolbox-dispatch": dispatch,
    }
    found: dict[str, dict] = {}
    for row in rows(data):
        metadata = row["metadata"]
        name = valid_name(metadata["name"], SERVICE_ID)
        require(name not in found)
        found[name] = row
        if name in previous:
            require(name == previous[name], "Review unconfigured legacy service")
        if metadata.get("labels", {}).get("application") == "productivity-intelligence":
            require(name in (assistant, toolbox, worker, dispatch), "Review legacy service label")
        if name == toolbox + "-dispatch":
            require(bool(worker), "Dispatch Toolbox found without a worker configuration")
        containers = row.get("spec", {}).get("template", {}).get("spec", {}).get("containers", [])
        for container in rows(containers):
            entrypoints = {"pacetrellis.dispatch:app", "productivity_intelligence.dispatch:app"}
            if entrypoints.intersection(container.get("args", [])):
                require(name == worker, "Unconfigured dispatch worker detected")
    return found


def check_clusters(data: Any, env: dict) -> None:
    """Block a second installation alongside a previous default or restore cluster."""
    prefix = f"projects/{env['GOOGLE_CLOUD_PROJECT']}/locations/{env['ALLOYDB_REGION']}/clusters/"
    clusters = rows(data)
    if env.get("CLOUD_OPERATION_TARGET") == "first-install":
        require(len(clusters) == 1 and clusters[0]["name"] == prefix + env["ALLOYDB_CLUSTER"],
                "Cannot verify the isolated first installation cluster")
    for row in clusters:
        require(row["name"].startswith(prefix), "AlloyDB cluster scope mismatch")
        name = valid_name(row["name"][len(prefix):])
        if name in {"productivity-cluster", "productivity-cluster-dr-restore"}:
            require(name == env["ALLOYDB_CLUSTER"], "Review unconfigured legacy AlloyDB cluster")


def inventory(data: Any, env: dict) -> str:
    region = env["REGION"]
    require(region == env["ALLOYDB_REGION"], "AlloyDB region mismatch")
    valid_name(env["GOOGLE_CLOUD_PROJECT"])
    valid_name(region)
    for key in ("ALLOYDB_CLUSTER", "ALLOYDB_INSTANCE", "ALLOYDB_READ_POOL"):
        valid_name(env[key])
    require(env["ENABLE_ALLOYDB_READ_POOL"] in {"true", "false"})
    try:
        validate_inventory(env)
    except ValueError as error:
        raise ShutdownError(str(error)) from error
    require(bool(re.fullmatch("[1-9][0-9]{0,4}", env["ALLOYDB_STATE_TIMEOUT_SECONDS"])))
    assistant, toolbox = env["ASSISTANT_SERVICE_NAME"], env["TOOLBOX_SERVICE_NAME"]
    worker = env.get("WORKER_SERVICE_NAME", "")
    services = [assistant, toolbox]
    if worker:
        services.extend([worker, toolbox + "-dispatch"])
    found = service_inventory(data, env)
    if env.get("CLOUD_OPERATION_TARGET") == "first-install":
        require(not worker and set(found) <= {toolbox}, "Unexpected first installation service")
        return toolbox if found else ""
    require(set(services) <= found.keys(), "Configured Cloud Run services missing from inventory")
    if env.get("SHUTDOWN_UPTIME_NAME"):
        url = found[assistant].get("status", {}).get("url", "")
        require(isinstance(url, str) and bool(re.fullmatch("https://" + ASSISTANT_HOST, url)),
                "Cannot verify hosted uptime target")
        return url.removeprefix("https://")
    return ""


def triggers(data: Any, kind: str, targets: list[str], env: dict) -> list[str]:
    collection, active = ("jobs", "ENABLED") if kind == "scheduler" else ("queues", "RUNNING")
    expected = env.get("DISPATCH_SCHEDULER_NAME" if kind == "scheduler" else "DISPATCH_QUEUE")
    prefix = f"projects/{env['GOOGLE_CLOUD_PROJECT']}/locations/{env['REGION']}/{collection}/"
    states: dict[str, str] = {}
    for row in rows(data):
        require(row["name"].startswith(prefix), "Trigger scope mismatch")
        pattern = SCHEDULER_ID if kind == "scheduler" else QUEUE_ID
        name = valid_name(row["name"][len(prefix):], pattern)
        require(name not in states)
        states[name] = row["state"]
        if kind == "scheduler" and name in {
            "productivity-lifecycle-resume", "productivity-lifecycle-suspend",
            "productivity-privacy-retention",
        }:
            require(name in targets or states[name] == "PAUSED", "Review legacy schedule")
    if env.get("CLOUD_OPERATION_TARGET") == "first-install":
        require(all(state == "PAUSED" for state in states.values()), "Unpaused trigger")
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


def uptime_checks(
    data: Any, project: str, *, approved_name: str = "", host: str = "",
) -> list[str]:
    """Select at most one approved assistant check, including renamed IDs in readback."""
    candidates = []
    for check in rows(data):
        name, display = check.get("name"), check.get("displayName")
        require(isinstance(name, str) and bool(name) and isinstance(display, str) and bool(display),
                "Incomplete uptime check inventory")
        if display in UPTIME_NAMES or name == approved_name:
            candidates.append(check)
    if not candidates:
        return []
    require(len(candidates) == 1, "Ambiguous hosted uptime check")
    check = candidates[0]
    require(check["displayName"] in UPTIME_NAMES and check["name"] == approved_name,
            "Hosted check requires the approved SHUTDOWN_UPTIME_NAME")
    match = re.fullmatch(
        rf"projects/{re.escape(project)}/uptimeCheckConfigs/({UPTIME_ID})", approved_name,
    )
    if not match:
        raise ShutdownError("Uptime check scope mismatch")
    require(bool(re.fullmatch(ASSISTANT_HOST, host))
            and check.get("monitoredResource") == {
                "type": "uptime_url", "labels": {"host": host, "project_id": project},
            }, "Hosted uptime target mismatch")
    http = check.get("httpCheck")
    require(isinstance(http, dict) and http.get("path") == "/health"
            and type(http.get("port")) is int and http["port"] == 443
            and http.get("useSsl") is True and http.get("validateSsl") is True
            and http.get("requestMethod", "GET") == "GET"
            and not any(http.get(key) for key in ("authInfo", "body", "headers"))
            and not check.get("contentMatchers")
            and not {"tcpCheck", "resourceGroup", "syntheticMonitor"}.intersection(check),
            "Hosted uptime endpoint mismatch")
    return [match[1]]


def check_executions(data: Any, env: dict) -> None:
    jobs = {env["PRIVACY_JOB_NAME"], env["MIGRATION_JOB_NAME"],
            env["LIFECYCLE_JOB_PREFIX"] + "-resume", env["LIFECYCLE_JOB_PREFIX"] + "-suspend"}
    jobs.update({"productivity-privacy", "productivity-migrate",
                 "productivity-lifecycle-resume", "productivity-lifecycle-suspend"})
    for execution in rows(data):
        if (env.get("CLOUD_OPERATION_TARGET") == "first-install"
                or execution["metadata"]["labels"]["run.googleapis.com/job"] in jobs):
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
    if env.get("CLOUD_OPERATION_TARGET") == "first-install":
        require(
            primary != pool and (pool in actions) == (env["ENABLE_ALLOYDB_READ_POOL"] == "true"),
            "First installation pool differs from the approved inventory",
        )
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
    if command in ("services", "bootstrap"):
        found = service_inventory(data, env)
        if command == "bootstrap":
            require(env["ASSISTANT_SERVICE_NAME"] not in found,
                    "Cannot prove absence for private bootstrap")
    elif command == "clusters":
        check_clusters(data, env)
    elif command == "inventory":
        host = inventory(data, env)
        if host:
            result = [host]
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
    elif command == "no-uptime":
        require(not rows(data), "Unexpected first installation uptime check")
    elif command == "uptime":
        result = uptime_checks(data, env["GOOGLE_CLOUD_PROJECT"],
                               approved_name=env.get("SHUTDOWN_UPTIME_NAME", ""), host=args[0])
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
