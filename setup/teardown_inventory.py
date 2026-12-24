"""Validate the reviewed full-teardown inventory and provider JSON without making requests."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from io import TextIOWrapper
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from setup.monitoring_spec import LOG_METRICS, POLICIES, conflicts_with_analytics_cpu
from setup.monitoring_spec import UPTIME_NAME as UPTIME
from setup.observability_contract import ObservabilityContract
from setup.runtime_monitoring import manifest

TARGETS = """
ASSISTANT_SERVICE_NAME TOOLBOX_SERVICE_NAME WORKER_SERVICE_NAME
MIGRATION_JOB_NAME LIFECYCLE_JOB_NAME PRIVACY_JOB_NAME
DISPATCH_SCHEDULER_NAME DISPATCH_QUEUE ALLOYDB_CLUSTER
BIGQUERY_DATASET BIGQUERY_CONNECTION_ID AR_REPO
ADMIN_DB_SECRET APP_DB_SECRET ANALYTICS_DB_SECRET PRIVACY_DB_SECRET
CDC_DB_SECRET PSEUDONYMIZATION_SECRET DATASTREAM_STREAM DATASTREAM_SOURCE_PROFILE
DATASTREAM_DESTINATION_PROFILE DATASTREAM_PRIVATE_CONNECTION DATASTREAM_LOCATION
ENABLE_CMEK KMS_KEYRING KMS_ALLOYDB_KEY KMS_BIGQUERY_KEY KMS_SECRET_KEY
ASSISTANT_SA TOOLBOX_SA MIGRATION_SA LIFECYCLE_SA PRIVACY_SA SCHEDULER_SA
LIFECYCLE_ROLE_ID BUDGET_NAME VPC_NETWORK VPC_SUBNET PSA_RANGE_NAME
""".split()
OPTIONAL = {"WORKER_SERVICE_NAME", "DISPATCH_SCHEDULER_NAME", "DISPATCH_QUEUE"}


def require(condition: object) -> None:
    if not condition:
        raise ValueError("Missing, ambiguous or unapproved inventory")


def unique(pairs: list[tuple[str, object]]) -> dict:
    data = dict(pairs)
    require(len(data) == len(pairs))
    return data


def rows(data: object) -> list[dict]:
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise ValueError("Expected an inventory of objects")
    return data


def budget_for_project(
    data: list[dict], account: str, project: str, number: str, target: str,
    approved: str | None = None,
) -> str:
    """Budget display names are account-wide. Never take over a shared budget."""
    require(re.fullmatch(r"[A-Z0-9]+(?:-[A-Z0-9]+)*", account))
    require(re.fullmatch(r"[1-9][0-9]*", number))
    require(re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", project))
    require(target)
    matches: list[str] = []
    seen: set[str] = set()
    for item in data:
        require(isinstance(item.get("displayName"), str))
        name = item["name"]
        require(re.fullmatch(rf"billingAccounts/{account}/budgets/[A-Za-z0-9_-]+", name))
        require(name not in seen)
        seen.add(name)
        if item["displayName"] != target:
            require(name != approved)
            continue
        scope = item["budgetFilter"]
        require(not scope.get("resourceAncestors") and not scope.get("subaccounts"))
        projects = scope["projects"]
        require(isinstance(projects, list) and projects)
        require(all(re.fullmatch(r"projects/[a-z0-9-]+", ref) for ref in projects))
        if set(projects).isdisjoint({f"projects/{project}", f"projects/{number}"}):
            require(name != approved)
            continue
        require(len(projects) == 1)
        matches.append(name)
    require(len(matches) <= 1)
    return matches[0] if matches else ""


def configured_targets(env: dict[str, str]) -> dict[str, str]:
    result = {key: env.get(key, "") for key in TARGETS}
    for key, value in result.items():
        if not value and key in OPTIONAL:
            continue
        if key.endswith("_SA"):
            domain = re.escape(env["PROJECT_ID"]) + r"\.iam\.gserviceaccount\.com"
            require(re.fullmatch(rf"[a-z][a-z0-9-]*@{domain}", value))
        elif key == "BUDGET_NAME":
            require(value.strip() and value.isprintable())
        else:
            require(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", value))
    require(result["ENABLE_CMEK"] in {"true", "false"})
    for suffix in ("_SECRET", "_SA", "_SERVICE_NAME", "_JOB_NAME", "_PROFILE"):
        values = [v for k, v in result.items() if k.endswith(suffix) and v]
        require(len(values) == len(set(values)))
    if result["WORKER_SERVICE_NAME"]:
        require(result["DISPATCH_QUEUE"])
        require(result["TOOLBOX_SERVICE_NAME"] + "-dispatch" not in {
            result["WORKER_SERVICE_NAME"], result["ASSISTANT_SERVICE_NAME"],
        })
    return result


def monitoring_targets(resources: dict, region: str) -> tuple[set[str], set[str], set[str]]:
    metrics = set(LOG_METRICS)
    policies = set(POLICIES)
    dashboards: set[str] = set()
    if resources["WORKER_SERVICE_NAME"]:
        # Find deployed resources even when monitoring is disabled.
        plan = manifest(
            resources["WORKER_SERVICE_NAME"], resources["DISPATCH_QUEUE"], region,
            ObservabilityContract(300, 0, 2000, 80, 70, False, True, False),
            assistant_service=resources["ASSISTANT_SERVICE_NAME"],
        )
        metrics.update(item["name"] for item in plan["log_metrics"])
        policies.update(plan["alert_signals"])
        dashboards.add(plan["dashboard"]["displayName"])
    return metrics, policies, dashboards


def approved_inventory() -> dict:
    env = dict(os.environ)
    path = Path(env["CLEANUP_INVENTORY_PATH"])
    require(path.is_file() and not path.is_symlink())
    with path.open("rb") as stream:
        raw = stream.read(65537)
    require(len(raw) <= 65536)
    require(hashlib.sha256(raw).hexdigest() == env["CLEANUP_INVENTORY_SHA256"])
    plan = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(plan, dict) and set(plan) == {
        "schema_version", "operation", "run_id", "project", "project_number", "region",
        "resources", "billing_account", "budget", "policies", "uptime", "kms_versions",
        "log_metrics", "dashboards",
    })
    require(type(plan["schema_version"]) is int and plan["schema_version"] == 1)
    require(plan["operation"] == "full-platform-teardown")
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", plan["run_id"]))
    require(plan["project"] == env["PROJECT_ID"] and plan["region"] == env["REGION"])
    require(re.fullmatch(r"[a-z]+-[a-z]+[0-9]+", plan["region"]))
    require(plan["project_number"] == env["CLEANUP_PROJECT_NUMBER"])
    require(plan["billing_account"] == env["CLEANUP_BILLING_ACCOUNT"])
    require(plan["resources"] == configured_targets(env))
    metrics, policies, dashboards = monitoring_targets(plan["resources"], plan["region"])
    require(plan["log_metrics"] == sorted(metrics))
    account = plan["billing_account"]
    budget_for_project([], account, plan["project"], plan["project_number"], env["BUDGET_NAME"])
    if plan["budget"] is not None:
        require(re.fullmatch(rf"billingAccounts/{account}/budgets/[A-Za-z0-9_-]+", plan["budget"]))
    for kind, permitted, collection in (
        ("policies", policies, "alertPolicies"),
        ("uptime", {UPTIME}, "uptimeCheckConfigs"),
        ("dashboards", dashboards, "dashboards"),
    ):
        approved = plan[kind]
        require(isinstance(approved, dict) and set(approved) <= permitted)
        require(len(approved) == len(set(approved.values())))
        for name in approved.values():
            project = f"({plan['project']}|{plan['project_number']})"
            require(re.fullmatch(rf"projects/{project}/{collection}/[A-Za-z0-9_-]+", name))
    keys = [env[f"KMS_{kind}_KEY"] for kind in ("ALLOYDB", "BIGQUERY", "SECRET")]
    versions = plan["kms_versions"]
    require(isinstance(versions, dict))
    if env["ENABLE_CMEK"] == "true":
        require(len(set(keys)) == 3 and set(versions) == set(keys))
    else:
        require(not versions)
    for values in versions.values():
        require(isinstance(values, list) and len(values) == len(set(values)))
        require(all(re.fullmatch(r"[1-9][0-9]*", version) for version in values))
    return plan


def resolve(kind: str, data: list[dict], plan: dict) -> list[str]:
    """Return only IDs present in both the independently reviewed plan and live inventory."""
    if kind == "budget":
        budget = budget_for_project(
            data, plan["billing_account"], plan["project"], plan["project_number"],
            plan["resources"]["BUDGET_NAME"], plan["budget"],
        )
        require(not budget or budget == plan["budget"])
        return [budget] if budget else []
    if kind.startswith("kms:"):
        key = kind.split(":", 1)[1]
        expected = plan["kms_versions"][key]
        result = []
        for item in data:
            project = f"({plan['project']}|{plan['project_number']})"
            ring = re.escape(plan["resources"]["KMS_KEYRING"])
            prefix = (
                rf"projects/{project}/locations/{re.escape(plan['region'])}/keyRings/{ring}"
                rf"/cryptoKeys/{re.escape(key)}/cryptoKeyVersions/"
            )
            require(re.fullmatch(prefix + r"[1-9][0-9]*", item["name"]))
            version = item["name"].rsplit("/", 1)[1]
            if item["state"] in {"DESTROYED", "DESTROY_SCHEDULED"}:
                continue
            require(item["state"] in {"ENABLED", "DISABLED"} and version in expected)
            result.append(version)
        require(len(result) == len(set(result)))
        return result
    _, policies, dashboards = monitoring_targets(plan["resources"], plan["region"])
    permitted = {"policies": policies, "uptime": {UPTIME}, "dashboards": dashboards}[kind]
    expected_ids = plan[kind]
    selected = []
    for item in data:
        display, name = item["displayName"], item["name"]
        require(isinstance(display, str) and isinstance(name, str))
        if display in permitted:
            require(expected_ids.get(display) == name)
            selected.append(name)
        else:
            require(kind != "policies" or not conflicts_with_analytics_cpu(display))
            require(name not in expected_ids.values())
    require(len(selected) == len(set(selected)))
    return selected


def project_bindings(plan: dict, data: dict) -> list[str]:
    """Only unconditional grants to the approved principals may be removed."""
    accounts = plan["resources"]
    number = plan["project_number"]
    roles = {
        accounts["ASSISTANT_SA"]: {
            "roles/aiplatform.user", "roles/mcp.toolUser", "roles/bigquery.jobUser",
            "roles/bigquery.dataViewer", "roles/bigquery.connectionUser", "roles/logging.logWriter",
            "roles/serviceusage.serviceUsageConsumer",
        },
        accounts["LIFECYCLE_SA"]: {
            f"projects/{plan['project']}/roles/{accounts['LIFECYCLE_ROLE_ID']}",
            "roles/logging.logWriter",
        },
        f"service-{number}@gcp-sa-alloydb.iam.gserviceaccount.com": {"roles/aiplatform.user"},
        f"service-{number}@gcp-sa-bigqueryconnection.iam.gserviceaccount.com": {
            "roles/alloydb.client",
        },
    }
    for field in ("TOOLBOX_SA", "MIGRATION_SA", "PRIVACY_SA"):
        roles[accounts[field]] = {"roles/alloydb.client", "roles/logging.logWriter"}
    expected = {
        f"serviceAccount:{account} {role}" for account, grants in roles.items() for role in grants
    }
    selected = []
    for item in rows(data["bindings"]):
        require(isinstance(item["members"], list) and isinstance(item["role"], str))
        for member in item["members"]:
            account = member.removeprefix("deleted:").split("?uid=", 1)[0]
            grant = f"{account} {item['role']}"
            if grant in expected:
                require(member == account and "condition" not in item)
                selected.append(grant)
    require(len(selected) == len(set(selected)))
    return selected


def main() -> None:
    mode, *args = sys.argv[1:]
    if mode == "metrics":
        for metric in approved_inventory()["log_metrics"]:
            print(metric)
        return
    data = json.load(sys.stdin, object_pairs_hook=unique)
    if mode == "provision-budget":
        account, project, number, target = args
        print(budget_for_project(rows(data), account, project, number, target))
    elif mode == "iam":
        for binding in project_bindings(approved_inventory(), data):
            print(binding)
    elif mode == "sink":
        require(data["name"] == "_Default")
        for item in rows(data.get("exclusions", [])):
            if item["name"] == "productivity-health-success":
                print(item["name"])
    elif mode == "peering":
        for item in rows(data):
            require(item["service"] != "servicenetworking.googleapis.com")
    else:
        for name in resolve(mode, rows(data), approved_inventory()):
            print(name)


if __name__ == "__main__":
    try:
        if isinstance(sys.stdout, TextIOWrapper):
            sys.stdout.reconfigure(newline="\n")
        main()
    except (ValueError, TypeError, AttributeError, OSError, KeyError, IndexError, RecursionError):
        sys.exit("Inventory missing, malformed, ambiguous or outside approved scope.")
