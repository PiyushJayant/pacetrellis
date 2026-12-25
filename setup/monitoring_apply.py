"""Reconcile managed monitoring resources only after scoped cloud approval."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from setup import monitoring_inventory as inventory
from setup.cloud_guard import require_cloud_approval
from setup.monitoring_contract import from_environment
from setup.monitoring_spec import (
    EXCLUSION_NAME,
    UPTIME_NAME,
    desired_resources,
    monitoring_enabled,
)
from setup.shutdown import ShutdownError, uptime_checks

Row = dict[str, Any]
Resources = dict[str, list[Row]]


@dataclass(frozen=True)
class Change:
    args: list[str]
    document: Row | None = None


def _execute(project: str, change: Change, directory: Path) -> None:
    args = [shutil.which("gcloud.cmd") or "gcloud", *change.args, f"--project={project}", "--quiet"]
    if change.document is not None:
        path = directory / "resource.json"
        path.write_text(json.dumps(change.document), encoding="utf-8")
        flag = "policy" if change.args[1] == "policies" else "config"
        args.append(f"--{flag}-from-file={path}")
    try:
        subprocess.run(
            args, check=True, capture_output=True, timeout=90,
            env={
                k: v for k, v in os.environ.items()
                if k not in {"SMOKE_ID_TOKEN", "ASSISTANT_INVOKER_TOKEN"}
            },
        )
    except (OSError, subprocess.SubprocessError):
        operation = " ".join(change.args[:3])
        raise RuntimeError(f"Monitoring command failed ({operation}). Recheck inventory.") from None


def _find(rows: list[Row], kind: str, name: str) -> Row | None:
    matches = [row for row in rows if inventory.resource_id(kind, row) == name]
    if len(matches) > 1:
        raise RuntimeError(f"Ambiguous managed {kind} resource: {name}")
    return matches[0] if matches else None


def _uptime_id(project: str, row: Row) -> str:
    # Pass only a short ID to the command, always scoped by --project.
    match = re.fullmatch(
        rf"projects/(?:{re.escape(project)}|[0-9]+)/uptimeCheckConfigs/([a-zA-Z0-9][a-zA-Z0-9_-]*)",
        str(row.get("name", "")),
    )
    if not match:
        raise RuntimeError("Invalid hosted uptime check resource name")
    return match[1]


def _uptime(project: str, actual: Row | None, wanted: Row) -> Change:
    http = wanted["httpCheck"]
    if actual is None:
        labels = wanted["monitoredResource"]["labels"]
        args = [
            "create", wanted["displayName"], "--resource-type=uptime-url",
            f"--resource-labels=host={labels['host']},project_id={project}", "--protocol=https",
        ]
    else:
        args = ["update", _uptime_id(project, actual)]
    return Change([
        "monitoring", "uptime", *args, f"--path={http['path']}", f"--port={http['port']}",
        "--validate-ssl=true", f"--period={int(wanted['period'][:-1]) // 60}",
        f"--timeout={wanted['timeout'][:-1]}",
    ])


def _exclusion(existing: bool, wanted: Row) -> Change:
    # The sink CLI treats any nonempty 'disabled' value as true, even 'false'.
    settings = (
        f"name={EXCLUSION_NAME},description={wanted['description']},filter={wanted['filter']}"
    )
    flag = f"--update-exclusion={settings},disabled=" if existing else f"--add-exclusion={settings}"
    return Change(["logging", "sinks", "update", "_Default", flag])


def _check(actual: Resources, expected: Resources, stage: str) -> None:
    drift = inventory.check_resources(actual, expected)
    if drift:
        raise RuntimeError(f"Monitoring {stage} failed: " + ", ".join(drift))


def _checked_removal(project: str, checks: list[Row], host: str) -> list[str]:
    try:
        return uptime_checks(
            checks, project, approved_name=os.getenv("SHUTDOWN_UPTIME_NAME", ""), host=host,
        )
    except ShutdownError as error:
        raise RuntimeError(f"Monitoring uptime removal blocked. {error}") from None


def _require_removable_uptime(project: str, checks: list[Row], host: str) -> None:
    # New IDs are assigned by the provider and cannot be approved in advance.
    if not _checked_removal(project, checks, host) or not any(
        row["displayName"] == UPTIME_NAME for row in checks
    ):
        raise RuntimeError("Automatic suspension requires an existing approved uptime check")


def _auto_suspend() -> bool:
    return (
        os.getenv("CLOUD_APPROVED_ACTION") == "full"
        and os.getenv("AUTO_SUSPEND_AFTER_DEPLOY") == "true"
    )


def plan_changes(
    project: str, actual: Resources, expected: Resources, *, host: str = "",
) -> list[Change]:
    """Validate the predicted result before issuing the first write.

    Keep existing policies, dashboards, metric descriptors, uptime targets and
    notification channels intact. Drift in those fields requires operator review.
    """
    if expected["uptime"] and _auto_suspend():
        _require_removable_uptime(project, actual["uptime"], host)
    projected = {kind: list(actual[kind]) for kind in expected}
    changes = []
    for kind in ("metrics", "policies", "dashboards", "uptime", "exclusions"):
        rows = projected[kind]
        for wanted in expected[kind]:
            name = inventory.resource_id(kind, wanted)
            current = _find(rows, kind, name)
            if current is None:
                if kind == "metrics":
                    changes.append(Change(["logging", "metrics", "create", name], wanted))
                elif kind == "uptime":
                    changes.append(_uptime(project, None, wanted))
                elif kind == "exclusions":
                    changes.append(_exclusion(False, wanted))
                else:
                    changes.append(Change(["monitoring", kind, "create"], wanted))
                rows.append(wanted)
                continue

            if kind == "metrics" and current.get("filter") != wanted["filter"]:
                patch = {field: wanted[field] for field in ("filter", "description")}
                updated = current | patch
                change = Change(["logging", "metrics", "update", name], patch)
            elif kind == "uptime":
                http = current.get("httpCheck")
                if not isinstance(http, dict):
                    raise RuntimeError("Hosted uptime check has an incompatible protocol")
                patch = {
                    field: wanted["httpCheck"][field] for field in ("path", "port", "validateSsl")
                }
                updated = current | {
                    "httpCheck": http | patch,
                    "period": wanted["period"], "timeout": wanted["timeout"],
                }
                if current == updated:
                    continue
                change = _uptime(project, current, wanted)
            elif kind == "exclusions":
                if current.get("filter") == wanted["filter"] and not current.get("disabled"):
                    continue
                updated = current | wanted
                change = _exclusion(True, wanted)
            else:
                continue
            changes.append(change)
            rows[rows.index(current)] = updated

    # A disabled check or health exclusion is an explicit removal of that
    # named control only. Never infer permission to remove other resources.
    if not expected["uptime"] and os.getenv("ENABLE_UPTIME_CHECK") == "false":
        selected = _checked_removal(project, projected["uptime"], host)
        if selected:
            changes.append(Change(["monitoring", "uptime", "delete", selected[0]]))
            projected["uptime"] = [
                row for row in projected["uptime"]
                if row["name"] != os.environ["SHUTDOWN_UPTIME_NAME"]
            ]
    if not expected["exclusions"] and os.getenv("EXCLUDE_HEALTH_CHECK_LOGS") == "false":
        exclusion = _find(projected["exclusions"], "exclusions", EXCLUSION_NAME)
        if exclusion:
            changes.append(Change([
                "logging", "sinks", "update", "_Default", f"--remove-exclusions={EXCLUSION_NAME}",
            ]))
            projected["exclusions"].remove(exclusion)
    _check(projected, expected, "preflight")
    return changes


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--check-auto-suspend", action="store_true")
    args = parser.parse_args(argv)
    project = os.getenv("GOOGLE_CLOUD_PROJECT", "")
    if args.check_auto_suspend:
        require_cloud_approval(project, "full")
        if not _auto_suspend() or not os.getenv("SHUTDOWN_UPTIME_NAME"):
            raise RuntimeError("Automatic suspension requires an approved SHUTDOWN_UPTIME_NAME")
        host = inventory.assistant_host(project)
        checks = inventory.gcloud_json([
            "monitoring", "uptime", "list-configs", "--project=" + project,
        ])
        _require_removable_uptime(project, checks, host)
        return
    require_cloud_approval(project, "monitoring-apply", "full", "resume")
    contract = from_environment()
    if not monitoring_enabled():
        print("[SKIP] Monitoring is disabled.")
        return
    check_host = contract.uptime_enabled or bool(os.getenv("SHUTDOWN_UPTIME_NAME"))
    host = inventory.assistant_host(project) if check_host else ""
    expected = desired_resources(contract, host)
    changes = plan_changes(project, inventory.fetch_inventory(project), expected, host=host)
    if changes:
        with tempfile.TemporaryDirectory(prefix="monitoring-") as directory:
            for change in changes:
                if change.args[:3] == ["monitoring", "uptime", "delete"]:
                    # Other changes may have taken time since preflight.
                    checks = inventory.fetch_inventory(project)["uptime"]
                    if _checked_removal(project, checks, host) != change.args[3:]:
                        raise RuntimeError("Hosted uptime check changed before removal")
                _execute(project, change, Path(directory))
    after = inventory.fetch_inventory(project)
    if contract.uptime_enabled and _auto_suspend():
        _require_removable_uptime(project, after["uptime"], host)
    if not contract.uptime_enabled and _checked_removal(project, after["uptime"], host):
        raise RuntimeError("Monitoring postcheck failed. Hosted uptime check remains")
    _check(after, expected, "postcheck")
    print(f"[OK] Verified monitoring inventory after {len(changes)} changes.")


if __name__ == "__main__":
    main()
