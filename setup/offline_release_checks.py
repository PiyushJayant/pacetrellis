"""Build an offline release-evidence manifest without cloud access."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import platform
import re
from datetime import UTC, datetime
from pathlib import Path

from setup.check_python import check_runtime
from setup.dr_contract import DrPlan
from setup.load_test import LoadTestContract
from setup.migration_runner import discover_migrations, migration_manifest_sha256
from setup.monitoring_contract import ObservabilityContract


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _executable_nodes(function: ast.FunctionDef):
    """Ignore guard calls inside unused inner functions and classes."""
    pending: list[ast.AST] = list(function.body)
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        yield node
        pending.extend(ast.iter_child_nodes(node))


def verify_operator_guard(path: Path, entry: str) -> None:
    """Check guard calls in the command body. Behavioral tests exercise denial paths."""
    source = path.read_text(encoding="utf-8")
    if path.suffix == ".py":
        guarded = any(
            isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Name)
            and node.value.func.id == "require_cloud_approval"
            for function in ast.parse(source).body
            if isinstance(function, ast.FunctionDef) and function.name == entry
            for node in _executable_nodes(function)
        )
    else:
        guarded = bool(
            re.search(r"(?m)(?:^\s*|^\s*[\w|*-]+\)\s+)require_cloud_approval(?:\s|$)", source)
        )
    if not guarded:
        raise RuntimeError(f"billable execution gate missing from {path.name}")


def build_evidence(root: Path) -> dict[str, object]:
    migrations = discover_migrations(root / "setup")
    load = LoadTestContract()
    load.validate()
    dr = DrPlan(
        project="offline-validation",
        region="us-central1",
        source_cluster="pacetrellis-cluster",
        source_instance="pacetrellis-instance",
        restore_cluster="pacetrellis-cluster-dr-restore",
        restore_instance="pacetrellis-dr-primary",
        pitr_timestamp="",
        rto_target_seconds=900,
        rpo_target_seconds=300,
    )
    dr.validate()
    observability = ObservabilityContract(300, 0, 2000, 80, 70, False, True, False)
    observability.validate()
    guarded_scripts = [root / "setup" / name for name in (
        "load_test.py", "dr_drill.sh", "monitoring.sh", "monitoring_inventory.py",
        "bigquery_setup.py", "native_bigquery_setup.py", "identity_setup.py",
        "smoke_test.py", "cdc_reconcile.py", "candidate_probe.py", "monitoring_apply.py",
        "rollout_stage_gate.py", "staging_probe.py", "provision.sh", "security_setup.sh",
        "datastream_setup.sh",
    )]
    for script in guarded_scripts:
        entry = {
            "identity_setup": "configure", "candidate_probe": "probe",
            "staging_probe": "staging_probe", "load_test": "_run",
        }.get(script.stem, "main")
        verify_operator_guard(script, entry)
    guarded_scripts.extend(root / "setup" / name for name in (
        "cloud_guard.py", "maintainer.py", "hosted_evidence.py",
        "job_guard.py", "cloud_operations.sh", "common.sh",
        "monitoring_spec.py", "monitoring_contract.py", "monitoring_render.py",
        "validate_config.py", "env_values.py", "job_ownership.py",
        "teardown_inventory.py", "deploy.sh", "dispatch_plan.py",
        "offline_images.py", "image_contract.py", "runtime_release.py",
        "rollout.py", "shutdown.py",
    ))
    guarded_scripts.extend(root / "pacetrellis" / name for name in (
        "resource_names.py", "config_values.py", "resilience.py",
        "console/index.html", "console/console.css", "console/console.js",
    ))
    guarded_scripts.extend(root / name for name in (
        "Dockerfile", "Dockerfile.migrate", "Dockerfile.toolbox",
        "Dockerfile.dispatch-toolbox", "frontend/package.json", "frontend/package-lock.json",
    ))
    guarded_scripts.append(root / "cleanup" / "teardown_platform.sh")
    return {
        "schema_version": 1,
        "evidence_type": "offline_release_contract",
        "generated_at": datetime.now(UTC).isoformat(),
        "python_version": platform.python_version(),
        "python_role": check_runtime(),
        "cloud_accessed": False,
        "cloud_change_performed": False,
        "status": "pass",
        "migration_manifest_sha256": migration_manifest_sha256(migrations),
        "migration_versions": [item.version for item in migrations],
        "load_test_contract": load.__dict__,
        "dr_contract": dr.evidence(),
        "observability_contract": observability.manifest(),
        "artifact_sha256": {
            str(path.relative_to(root)).replace("\\", "/"): sha256(path)
            for path in guarded_scripts
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence", default="")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent.parent
    payload = build_evidence(root)
    rendered = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    if args.evidence:
        Path(args.evidence).write_text(rendered, encoding="utf-8")
    print(rendered, end="")


if __name__ == "__main__":
    main()
