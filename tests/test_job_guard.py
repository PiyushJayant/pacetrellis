"""Offline validation of approved Cloud Run execution and deployment arguments."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from setup import cdc_contract, cdc_database, lifecycle, migrate, privacy_job

PROJECT = "test-project"
TARGET = f"projects/{PROJECT}/locations/us-central1/clusters/example/instances/primary"
REQUEST = "22222222-2222-4222-8222-222222222222"
ACTIONS = {
    "migrate": "schema",
    "cdc-prepare": "schema",
    "cdc-cleanup": "schema",
    "retention": "privacy",
    f"erase/{REQUEST}": "privacy",
    "resume": "database-resume",
    "suspend": "database-suspend",
}


def configure(monkeypatch, action):
    job = ACTIONS[action]
    settings = {
        "GOOGLE_CLOUD_PROJECT": PROJECT,
        "APPROVED_JOB_SCOPE": f"{PROJECT}/{job}/{action}",
        "CLOUD_RUN_JOB": job,
        "CLOUD_RUN_EXECUTION": f"{job}-abc12",
        "ALLOYDB_INSTANCE_URI": TARGET,
        "ALLOYDB_DATABASE": "example",
        "ALLOYDB_CLUSTER": "example",
        "ALLOYDB_REGION": "us-central1",
        "ALLOYDB_INSTANCE": "primary",
        "ALLOYDB_ADDITIONAL_INSTANCES": "",
        "ADMIN_DB_USER": "admin",
        "ADMIN_DB_PASSWORD": "fixture",
        "PRIVACY_DB_USER": "privacy",
        "PRIVACY_DB_PASSWORD": "fixture",
    }
    if action.startswith("cdc-"):
        settings.update(
            REGION="us-central1", CDC_DB_USER="cdc", DATASTREAM_PUBLICATION="pub",
            DATASTREAM_REPLICATION_SLOT="slot", DATASTREAM_SOURCE_SCHEMA="public",
            DATASTREAM_SOURCE_TABLE="analytics_export_events",
        )
        settings["CDC_SCOPE_SHA256"] = cdc_contract.database_scope(settings)
    for key, value in settings.items():
        monkeypatch.setenv(key, value)


@pytest.mark.parametrize("action", ["cdc-prepare", "cdc-cleanup"])
@pytest.mark.parametrize("key", [
    "ALLOYDB_INSTANCE_URI", "ALLOYDB_DATABASE", "DATASTREAM_PUBLICATION", "CDC_DB_USER",
    "DATASTREAM_REPLICATION_SLOT", "DATASTREAM_SOURCE_SCHEMA", "DATASTREAM_SOURCE_TABLE",
    "CDC_SCOPE_SHA256",
])
def test_stale_cdc_job_cannot_open_connection(monkeypatch, clients, action, key):
    configure(monkeypatch, action)
    monkeypatch.setenv(key, TARGET + "-other" if key == "ALLOYDB_INSTANCE_URI" else "other")
    with pytest.raises(RuntimeError, match="approved scope"):
        invoke(monkeypatch, action)
    clients.assert_not_called()


def invoke(monkeypatch, action):
    if action == "migrate":
        return migrate.main()
    if action in {"suspend", "resume"}:
        monkeypatch.setattr(sys, "argv", ["lifecycle", "--action", action])
        return lifecycle.main()
    if action.startswith("cdc-"):
        monkeypatch.setattr(sys, "argv", ["cdc_database", action.removeprefix("cdc-")])
        return cdc_database.main()
    op, _, request = action.partition("/")
    return privacy_job.run(op, request or None)


@pytest.fixture
def clients(monkeypatch):
    client = MagicMock()
    for module in (cdc_database, migrate, privacy_job):
        monkeypatch.setattr(module, "Connector", client)
    monkeypatch.setattr(lifecycle.google.auth, "default", client)
    return client


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize("missing", [
    "CLOUD_RUN_EXECUTION", "CLOUD_RUN_JOB", "GOOGLE_CLOUD_PROJECT", "APPROVED_JOB_SCOPE",
])
def test_no_ambient_or_local_authority(monkeypatch, clients, action, missing):
    configure(monkeypatch, action)
    monkeypatch.delenv(missing)
    monkeypatch.setenv("CLOUD_OPERATION_ACTIVE", "true")
    with pytest.raises(RuntimeError, match="job approval"):
        invoke(monkeypatch, action)
    clients.assert_not_called()


@pytest.mark.parametrize(("approved", "attempt"), [
    ("migrate", "cdc-prepare"), ("cdc-prepare", "cdc-cleanup"), ("cdc-cleanup", "migrate"),
    ("suspend", "resume"), ("resume", "suspend"), ("retention", f"erase/{REQUEST}"),
    (f"erase/{REQUEST}", "erase/11111111-1111-4111-8111-111111111111"),
])
def test_args_alone_cannot_change_approved_action(monkeypatch, clients, approved, attempt):
    configure(monkeypatch, approved)
    with pytest.raises(RuntimeError, match="job approval"):
        invoke(monkeypatch, attempt)
    clients.assert_not_called()


@pytest.mark.parametrize(("key", "value"), [
    ("GOOGLE_CLOUD_PROJECT", "other-project"),
    ("CLOUD_RUN_JOB", "another-job"),
    ("CLOUD_RUN_EXECUTION", " "),
    ("CLOUD_RUN_EXECUTION", "schema-abc12"),
    ("CLOUD_RUN_EXECUTION", "privacy-erase-abc12"),
    ("CLOUD_RUN_EXECUTION", "privacy"),
    ("APPROVED_JOB_SCOPE", "test-project/privacy/retention/extra"),
    ("ALLOYDB_INSTANCE_URI", TARGET.replace(PROJECT, "other-project")),
    ("ALLOYDB_INSTANCE_URI", TARGET.replace(PROJECT, PROJECT + "-suffix")),
    ("ALLOYDB_INSTANCE_URI", TARGET + "/../other"),
    ("ALLOYDB_INSTANCE_URI", TARGET + "?test"),
])
def test_mismatched_job_or_target_fails_before_connector(monkeypatch, clients, key, value):
    configure(monkeypatch, "retention")
    monkeypatch.setenv(key, value)
    with pytest.raises(RuntimeError, match="job approval|approved job project"):
        invoke(monkeypatch, "retention")
    clients.assert_not_called()


@pytest.mark.parametrize(("operation", "request_id"), [
    ("erase", None), ("erase", "malformed"), ("erase", REQUEST.replace("-", "")),
    ("unknown", REQUEST), ("retention", REQUEST),
])
def test_reject_bad_erasure_before_connecting(monkeypatch, clients, operation, request_id):
    configure(monkeypatch, f"erase/{REQUEST}")
    with pytest.raises(ValueError):
        privacy_job.run(operation, request_id)
    clients.assert_not_called()


@pytest.mark.parametrize("action", ["cdc-prepare", "cdc-cleanup", "retention", f"erase/{REQUEST}"])
def test_authorized_database_action_uses_checked_target(monkeypatch, clients, action):
    configure(monkeypatch, action)
    operation = MagicMock(return_value={})
    if action.startswith("cdc-"):
        monkeypatch.setattr(cdc_database, action.removeprefix("cdc-"), operation)
    else:
        name = "run_retention" if action == "retention" else "run_erasure"
        monkeypatch.setattr(privacy_job, name, operation)
    invoke(monkeypatch, action)
    connector = clients.return_value
    assert connector.connect.call_args.args == (TARGET, "pg8000")
    connection = connector.connect.return_value
    extra = [REQUEST] if action.startswith("erase/") else []
    operation.assert_called_once_with(connection, *extra)
    connection.close.assert_called_once()
    connector.close.assert_called_once()


@pytest.mark.parametrize(("action", "policy"), [("resume", "ALWAYS"), ("suspend", "NEVER")])
def test_authorized_lifecycle_only_touches_configured_instances(
    monkeypatch, clients, action, policy,
):
    configure(monkeypatch, action)
    monkeypatch.setenv("ALLOYDB_ADDITIONAL_INSTANCES", "replica,primary")
    clients.return_value = (MagicMock(), PROJECT)
    send = MagicMock()
    send.return_value.__enter__.return_value.read.return_value = b'{"name":"operation"}'
    monkeypatch.setattr(lifecycle.urllib.request, "urlopen", send)
    invoke(monkeypatch, action)
    assert send.call_count == 2
    for call, instance in zip(send.call_args_list, ("primary", "replica"), strict=True):
        request = call.args[0]
        target = TARGET.replace("primary", instance)
        url = f"https://alloydb.googleapis.com/v1/{target}?updateMask=activationPolicy"
        assert request.full_url == url
        assert json.loads(request.data) == {"name": target, "activationPolicy": policy}


def test_lifecycle_rejects_unsafe_resource_before_credentials(monkeypatch, clients):
    configure(monkeypatch, "resume")
    monkeypatch.setenv("ALLOYDB_CLUSTER", "example/../../other")
    with pytest.raises(ValueError, match="unsupported"):
        invoke(monkeypatch, "resume")
    clients.assert_not_called()


def test_deployment_binds_job_scopes_and_uses_per_execution_overrides(tmp_path):
    """Run real job deployment functions with no shell configuration or external programs."""
    bash = shutil.which("bash")
    if os.name == "nt":
        bash = shutil.which(str(Path(os.environ["ProgramFiles"]) / "Git/bin/bash.exe"))
    if not bash:
        pytest.skip("Bash required to exercise job deployment arguments")
    deploy = Path("setup/deploy.sh").read_text(encoding="utf-8")
    functions = deploy[
        deploy.index("run_migration() {"):deploy.index("ensure_bigquery_connection()")
    ]
    cdc = Path("setup/datastream_setup.sh").read_text(encoding="utf-8")
    overrides = [
        line.strip().split(" >/dev/null")[0] for line in cdc.replace("\\\n", " ").splitlines()
        if line.strip().startswith("gcloud run jobs execute")
    ]
    assert len(overrides) == 2
    script = functions + r"""
set -eo pipefail
secret_version() { echo 1; }
ensure_scheduler_job() { :; }
gcloud() {
  if [[ "$1 $2" == 'run jobs' && "$3" =~ ^(deploy|execute)$ ]]; then
    printf '%s\n' "$*"
  fi
}
PROJECT_ID=test-project REGION=us-central1 ALLOYDB_REGION=us-central1
ALLOYDB_CLUSTER=example ALLOYDB_INSTANCE=primary
MIGRATION_JOB_NAME=schema PRIVACY_JOB_NAME=privacy LIFECYCLE_JOB_PREFIX=database
ENABLE_SCHEDULED_LIFECYCLE=true ENABLE_SCHEDULED_PRIVACY=true
run_migration
deploy_lifecycle_automation
deploy_privacy_job
""" + f'execute_privacy_erasure {REQUEST} <<<"ERASE_REQUEST_{REQUEST}"\n' + "\n".join(overrides)
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-s"], cwd=tmp_path, text=True, input=script,
        capture_output=True, timeout=15,
        env={"PATH": "", "SYSTEMROOT": os.getenv("SYSTEMROOT", "")},
    )
    assert result.returncode == 0, result.stderr
    seen = set()
    for line in result.stdout.splitlines():
        words = line.split()
        if words[:2] != ["run", "jobs"] or not any(w.startswith("--args=") for w in words):
            continue
        kind, job = words[2:4]
        flag = "--set-env-vars=" if kind == "deploy" else "--update-env-vars="
        env = next(w.removeprefix(flag) for w in words if w.startswith(flag))
        settings = dict(pair.split("=", 1) for pair in env.split(","))
        scope = settings["APPROVED_JOB_SCOPE"]
        project, approved_job, action = scope.split("/", 2)
        assert (project, approved_job) == (PROJECT, job)
        assert ACTIONS[action] == job
        arguments = {
            "migrate": "setup.migrate",
            "retention": "setup.privacy_job,retention",
            f"erase/{REQUEST}": f"setup.privacy_job,erase,--request-id={REQUEST}",
            "cdc-prepare": "setup.cdc_database,prepare",
            "cdc-cleanup": "setup.cdc_database,cleanup",
            "resume": "setup.lifecycle,--action=resume",
            "suspend": "setup.lifecycle,--action=suspend",
        }
        assert f"--args=-m,{arguments[action]}" in words
        if kind == "deploy":
            assert settings["GOOGLE_CLOUD_PROJECT"] == PROJECT
            assert not (
                {"BILLING_ACK", "ENABLE_BILLABLE_OPERATIONS", "CLOUD_OPERATION_ACTIVE"}
                & set(settings)
            )
            if job in {"privacy", "schema"}:
                assert settings["ALLOYDB_INSTANCE_URI"] == TARGET
        else:
            assert action.startswith(("erase/", "cdc-"))
        seen.add(action)
    assert seen == set(ACTIONS)


@pytest.mark.parametrize(("key", "value"), [
    ("GOOGLE_CLOUD_PROJECT", "BAD/PROJECT"),
    ("CLOUD_RUN_EXECUTION", ""),
    ("APPROVED_JOB_SCOPE", ""),
    ("CLOUD_RUN_JOB", "privacy-extra/bad"),
])
def test_empty_or_invalid_job_identity_fails_before_connector(monkeypatch, clients, key, value):
    configure(monkeypatch, "retention")
    monkeypatch.setenv(key, value)
    with pytest.raises(RuntimeError, match="job approval"):
        invoke(monkeypatch, "retention")
    clients.assert_not_called()
