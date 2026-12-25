"""Print an offline review plan. No configuration loading, credentials or apply mode."""

from __future__ import annotations

import argparse
import base64
import json
import re

from pacetrellis.resource_names import QUEUE_ID
from setup.migration_runner import DISPATCH_ROLE, LEGACY_DISPATCH_ROLE

_ORIGIN = r"https://(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+run\.app"


def plan(
    project: str,
    region: str,
    url: str,
    toolbox_url: str,
    dispatch_toolbox_url: str,
    queue: str = "workflow",
    *,
    dispatch_role: str = DISPATCH_ROLE,
) -> dict:
    """Build a disabled configuration overlay for the approved assistant image."""
    for name, value, pattern in (
        ("project", project, r"[a-z][a-z0-9-]{4,28}[a-z0-9]"),
        ("region", region, r"[a-z]+-[a-z]+[0-9]+"),
        ("url", url, _ORIGIN),
        ("toolbox-url", toolbox_url, _ORIGIN),
        ("dispatch-toolbox-url", dispatch_toolbox_url, _ORIGIN),
        ("queue", queue, QUEUE_ID),
    ):
        if not re.fullmatch(pattern, value):
            raise ValueError(f"Invalid {name}")
    if dispatch_role not in (DISPATCH_ROLE, LEGACY_DISPATCH_ROLE):
        raise ValueError("Unknown migration dispatch role")
    if len({url, toolbox_url, dispatch_toolbox_url}) != 3:
        raise ValueError("The worker and both Toolbox services require distinct origins")

    domain = f"@{project}.iam.gserviceaccount.com"
    runtime_sa_email = f"workflow-runtime{domain}"
    scheduler_invoker_sa_email = f"workflow-scan{domain}"
    tasks_invoker_sa_email = f"workflow-work{domain}"
    dispatch_worker_url = url
    queue_path = f"projects/{project}/locations/{region}/queues/{queue}"
    return {
        "schema_version": 3,
        "mode": "plan",
        "cloud_accessed": False,
        "cloud_change_performed": False,
        "requires_cloud_approval": True,
        "dispatch_toolbox": {
            "url": dispatch_toolbox_url,
            "dockerfile": "Dockerfile.dispatch-toolbox",
            "image": "approved private dispatch Toolbox image pinned by digest",
            "manifest": "mcp_toolbox/dispatch.yaml",
            "service_account": f"workflow-toolbox{domain}",
            "allow_unauthenticated": False,
            "min_instances": 0,
            "port": 5000,
            "database": {
                "group": dispatch_role,
                "login_setting": "DISPATCH_DB_USER",
                "password_runtime_setting": "DISPATCH_DB_PASSWORD",
                "password_secret_id_setting": "DISPATCH_DB_SECRET",
                "requires_separate_login": True,
                "requires_pinned_secret_version": True,
            },
            "preconditions": [
                "Verify migration 0016 and denial of dispatch access by the assistant role.",
                "Match the group to dispatch_role in the verified migration evidence.",
                f"Approve a dedicated database login inheriting only {dispatch_role}.",
                "Grant only this Toolbox service access to the dedicated password secret.",
                "Verify worker and assistant cannot invoke each other's Toolbox.",
            ],
        },
        "service": {
            "image": "approved assistant image pinned by digest",
            "command": ["uvicorn"],
            "args": [
                "pacetrellis.dispatch:app",
                "--app-dir",
                "/app/agents",
                "--host",
                "0.0.0.0",
                "--port",
                "8080",
            ],
            "min_instances": 0,
            "max_instances": 2,
            "timeout_seconds": 120,
            "allow_unauthenticated": False,
            "service_account": runtime_sa_email,
            "base_config": "Supply the validated Settings configuration and pinned secret "
            "references separately. Apply these overrides to the worker only.",
            "environment_overrides": {
                "ENABLE_WORKFLOW_DISPATCH": "false",
                "GOOGLE_CLOUD_PROJECT": project,
                "REGION": region,
                "ENVIRONMENT": "production",
                "APP_MODE": "full",
                "AUTH_MODE": "identity_platform",
                "DISPATCH_URL": dispatch_worker_url,
                "DISPATCH_QUEUE": queue,
                "DISPATCH_SCHEDULER_SA": scheduler_invoker_sa_email,
                "DISPATCH_TASKS_SA": tasks_invoker_sa_email,
                "TOOLBOX_URL": dispatch_toolbox_url,
                "TOOLBOX_AUDIENCE": dispatch_toolbox_url,
            },
        },
        "iam": [
            {
                "resource": dispatch_worker_url,
                "role": "roles/run.invoker",
                "accounts": [scheduler_invoker_sa_email, tasks_invoker_sa_email],
            },
            {
                "resource": dispatch_toolbox_url,
                "role": "roles/run.invoker",
                "accounts": [runtime_sa_email],
            },
            {
                "resource": queue_path,
                "role": "roles/cloudtasks.enqueuer",
                "accounts": [runtime_sa_email],
            },
            {
                "resource": tasks_invoker_sa_email,
                "role": "roles/iam.serviceAccountUser",
                "accounts": [runtime_sa_email],
            },
        ],
        "queue": {
            "name": queue_path,
            "paused": True,
            "rateLimits": {"maxDispatchesPerSecond": 2, "maxConcurrentDispatches": 4},
            "retryConfig": {
                "maxAttempts": 5,
                "minBackoff": "5s",
                "maxBackoff": "60s",
                "maxDoublings": 3,
            },
            "per_task_target": {
                "httpMethod": "POST",
                "url": f"{dispatch_worker_url}/internal/work",
                "oidcToken": {
                    "serviceAccountEmail": tasks_invoker_sa_email,
                    "audience": dispatch_worker_url,
                },
            },
        },
        "scheduler": {
            "paused": True,
            "schedule": "*/5 * * * *",
            "timeZone": "UTC",
            "httpTarget": {
                "httpMethod": "POST",
                "uri": f"{dispatch_worker_url}/internal/scan",
                "headers": {"Content-Type": "application/json"},
                "body": base64.b64encode(b'{"limit":10}').decode("ascii"),
                "oidcToken": {
                    "serviceAccountEmail": scheduler_invoker_sa_email,
                    "audience": dispatch_worker_url,
                },
            },
        },
        "suspend": [
            "Pause Scheduler, then pause the queue and wait for in-flight calls to settle.",
            "Disable workflow dispatch before suspending the database.",
        ],
        "rollback": [
            "Keep both triggers paused. Restore the last verified compatible worker revision.",
            "Reconcile pending job IDs and leases before approving queue and Scheduler resume.",
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("project", "region", "url", "toolbox-url", "dispatch-toolbox-url"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--queue", default="workflow")
    parser.add_argument(
        "--dispatch-role", choices=(DISPATCH_ROLE, LEGACY_DISPATCH_ROLE), default=DISPATCH_ROLE,
        help="Database group from verified migration evidence",
    )
    try:
        result = plan(**vars(parser.parse_args()))
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
