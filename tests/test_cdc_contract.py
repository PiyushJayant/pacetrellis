from __future__ import annotations

import json
import sys
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from setup import cdc_database, cdc_reconcile, evaluate_cdc_trigger, native_bigquery_setup
from setup.cdc_contract import build_contract, verify_resource
from setup.cdc_reconcile import evidence_sha256 as reconciliation_sha256
from setup.cdc_reconcile import verify as verify_reconciliation
from setup.evaluate_cdc_trigger import (
    Metrics,
    build_evidence,
    evidence_sha256,
    verify_evidence,
)

SOURCE = "test-project/us-central1/primary"


def environment() -> dict[str, str]:
    return {
        "DATASTREAM_SOURCE_SCHEMA": "public",
        "DATASTREAM_SOURCE_TABLE": "analytics_export_events",
        "DATASTREAM_PEERING_CIDR": "10.30.0.0/29",
        "DATASTREAM_DATA_FRESHNESS_SECONDS": "900",
        "DATASTREAM_PUBLICATION": "productivity_analytics_export",
        "DATASTREAM_REPLICATION_SLOT": "productivity_analytics_export_slot",
        "GOOGLE_CLOUD_PROJECT": "example-project",
        "BIGQUERY_DATASET": "productivity_analytics",
    }


def test_cdc_contract_is_single_table_sanitized_merge_mode():
    contract = build_contract(environment())
    schemas = contract["source"]["includeObjects"]["postgresqlSchemas"]
    assert schemas == [
        {"schema": "public", "postgresqlTables": [{"table": "analytics_export_events"}]}
    ]
    assert contract["destination"]["merge"] == {}
    rendered = str(contract)
    for forbidden in ("tenant_id", "subject_id", "title", "content", "embedding"):
        assert forbidden not in rendered
    rules = contract["rules"][0]["customizationRules"]
    assert rules[0]["bigqueryPartitioning"]["timeUnitPartition"]["column"] == "occurred_at"
    assert rules[1]["bigqueryClustering"]["columns"] == [
        "tenant_token", "subject_token", "event_type"
    ]


def test_cdc_contract_rejects_broader_source_scope():
    values = environment()
    values["DATASTREAM_SOURCE_TABLE"] = "activity_events"
    with pytest.raises(ValueError, match="restricted"):
        build_contract(values)


def _approved_evidence(metrics: Metrics, *, now: datetime, **overrides):
    defaults = {
        "source": SOURCE,
        "window_start": now - timedelta(days=max(metrics.sustained_days, 1)),
        "window_end": now,
        "producer": "metrics-runner@test-project.iam.gserviceaccount.com",
        "reviewer": "sre-reviewer@example.org",
        "reviewed_at": now,
        "measured_at": now,
    }
    settings = defaults | overrides
    daily = asdict(metrics)
    days = daily.pop("sustained_days")
    daily["sample_count"] = metrics.sample_count // days
    settings["daily_metrics"] = [
        daily | {"window_start": (settings["window_start"] + timedelta(days=i)).isoformat()}
        for i in range(days)
    ]
    return build_evidence(metrics, now=now, **settings)


def test_cdc_evidence_is_threshold_bound_current_and_tamper_evident():
    now = datetime.now(UTC)
    evidence = _approved_evidence(Metrics(6, 8, 50, 3, 8, 7, sample_count=700), now=now)
    digest = evidence_sha256(evidence)
    verify_evidence(evidence, digest, now=now, expected_source=evidence["source"])
    evidence["metrics"]["p95_seconds"] = 1
    with pytest.raises(ValueError, match="checksum"):
        verify_evidence(evidence, digest, now=now, expected_source=SOURCE)


def test_evaluator_output_round_trips_through_independent_verification(
    tmp_path, monkeypatch, capsys,
):
    now = datetime.now(UTC)
    valid = _approved_evidence(Metrics(6, 8, 50, 3, 8, 7, 700), now=now)
    measurements = tmp_path / "metrics.json"
    measurements.write_text(json.dumps({
        **valid["metrics"], "daily_metrics": valid["daily_metrics"],
    }))
    output = tmp_path / "evidence.json"
    monkeypatch.setattr(sys, "argv", [
        "evaluate_cdc_trigger", "evaluate", str(measurements),
        "--source", SOURCE, "--window-start", valid["window_start"],
        "--window-end", valid["window_end"], "--producer", valid["review"]["producer"],
        "--reviewer", valid["review"]["reviewer"], "--reviewed-at", valid["review"]["reviewed_at"],
        "--output", str(output),
    ])
    evaluate_cdc_trigger.main()
    digest = capsys.readouterr().out.splitlines()[-1].removeprefix("sha256=")
    assert digest == evidence_sha256(valid)
    assert json.loads(output.read_bytes()) == valid
    assert valid["automatic_change_performed"] is False
    monkeypatch.setattr(sys, "argv", [
        "evaluate_cdc_trigger", "verify", str(output),
        "--expected-sha256", digest, "--expected-source", SOURCE,
    ])
    evaluate_cdc_trigger.main()
    assert "[OK]" in capsys.readouterr().out


@pytest.mark.parametrize("problem", [
    "missing", "sparse", "overlap", "mixed_trigger", "count", "early_review", "future", "stale",
])
def test_producer_refuses_unverified_daily_recommendations(problem):
    now = datetime.now(UTC)
    end = now - timedelta(hours=1)
    metrics = Metrics(6, 8, 50, 3, 8, 7, 700)
    daily = _approved_evidence(metrics, now=end)["daily_metrics"]
    reviewed = measured = end
    if problem == "missing":
        daily = None
    elif problem == "sparse":
        daily[0]["sample_count"] = 99
    elif problem == "overlap":
        daily[2]["window_start"] = daily[1]["window_start"]
    elif problem == "mixed_trigger":
        daily[0].update(p95_seconds=2, read_pool_cpu_percent=90)
    elif problem == "count":
        daily[0]["sample_count"] = 101
    elif problem == "early_review":
        measured = now
    elif problem == "future":
        reviewed = now + timedelta(seconds=1)
    else:
        now += timedelta(days=1)
    with pytest.raises(ValueError):
        build_evidence(
            metrics, daily_metrics=daily, window_start=end - timedelta(days=7), window_end=end,
            source=SOURCE, producer="producer", reviewer="reviewer", reviewed_at=reviewed,
            measured_at=measured, now=now,
        )


def test_cdc_evidence_rejects_stale_or_healthy_measurements():
    now = datetime.now(UTC)
    stale = _approved_evidence(
        Metrics(6, 8, 50, 3, 8, 7, sample_count=700), now=now - timedelta(days=2)
    )
    with pytest.raises(ValueError, match="stale"):
        verify_evidence(
            stale, evidence_sha256(stale), now=now, expected_source=SOURCE
        )
    healthy = _approved_evidence(Metrics(1, 2, 20, 0, 2, 7, sample_count=700), now=now)
    with pytest.raises(ValueError, match="do not justify"):
        verify_evidence(
            healthy, evidence_sha256(healthy), now=now, expected_source=SOURCE
        )


@pytest.mark.parametrize("metrics_args", [
    (6, 12, 50, 3, 8, 6, 100),   # p99 > 10s transient spike (6 days)
    (6, 8, 50, 3, 8, 6, 100),    # p95 > 5s transient spike (6 days)
    (2, 3, 75, 3, 2, 6, 100),    # CPU > 70% transient spike (6 days)
    (2, 3, 20, 12, 2, 6, 100),   # CRUD > 10% transient spike (6 days)
    (2, 3, 20, 3, 12, 6, 100),   # concurrency >= 10 transient spike (6 days)
])
def test_every_hard_trigger_requires_seven_sustained_days(metrics_args):
    from setup.evaluate_cdc_trigger import decision

    result = decision(Metrics(*metrics_args))
    assert result["recommendation"] == "investigate"
    assert not any(result["hard_triggers"].values())
    assert result["automatic_change_performed"] is False


@pytest.mark.parametrize("bad_kwargs", [
    {"sample_count": 99},
    {"sample_count": True},
    {"sustained_days": False},
    {"concurrent_users": 1.5},
    {"p95_seconds": float("nan")},
    {"p99_seconds": float("inf")},
    {"read_pool_cpu_percent": 101},
    {"crud_degradation_percent": -1},
    {"p95_seconds": 8, "p99_seconds": 7},  # unordered percentiles
])
def test_cdc_metrics_reject_sparse_non_finite_untyped_and_unordered(bad_kwargs):
    base = {
        "p95_seconds": 6, "p99_seconds": 11, "read_pool_cpu_percent": 50,
        "crud_degradation_percent": 3, "concurrent_users": 8,
        "sustained_days": 7, "sample_count": 100,
    }
    with pytest.raises(ValueError):
        Metrics(**(base | bad_kwargs)).validate()


def test_cdc_evidence_requires_window_binding_source_and_independent_review():
    from setup.evaluate_cdc_trigger import _parse_strict_json

    now = datetime.now(UTC)
    metrics = Metrics(6, 11, 50, 3, 8, 7, sample_count=700)
    with pytest.raises(ValueError, match="shorter"):
        _approved_evidence(metrics, now=now, window_start=now - timedelta(days=6))
    with pytest.raises(ValueError, match="independent reviewer"):
        _approved_evidence(metrics, now=now, reviewer="runner@example.org",
                           producer="runner@example.org")
    pending = _approved_evidence(metrics, now=now, reviewer=None, reviewed_at=None)
    with pytest.raises(ValueError, match="invalid or placeholder"):
        verify_evidence(
            pending, evidence_sha256(pending), now=now, expected_source=SOURCE
        )
    approved = _approved_evidence(metrics, now=now)
    with pytest.raises(ValueError, match="source mismatch"):
        verify_evidence(approved, evidence_sha256(approved), now=now,
                        expected_source="other-project/us-central1/primary")
    with pytest.raises(ValueError, match="non-finite"):
        _parse_strict_json('{"p95_seconds": NaN}')
    with pytest.raises(ValueError, match="duplicate"):
        _parse_strict_json('{"p95_seconds": 1, "p95_seconds": 2}')
    stale_review = _approved_evidence(metrics, now=now - timedelta(hours=30))
    stale_review["measured_at"] = now.isoformat()
    stale_review["review"]["reviewed_at"] = (now - timedelta(hours=25)).isoformat()
    with pytest.raises(ValueError, match="measurement window is stale"):
        verify_evidence(
            stale_review, evidence_sha256(stale_review), now=now, expected_source=SOURCE
        )
    bad_review = dict(approved)
    bad_review["review"] = {
        **approved["review"], "reviewed_at": (now - timedelta(days=2)).isoformat()
    }
    with pytest.raises(ValueError, match="review timestamp is invalid"):
        verify_evidence(
            bad_review, evidence_sha256(bad_review), now=now, expected_source=SOURCE
        )


@pytest.mark.parametrize("problem", [
    "restamped", "missing", "gap", "sparse", "alternate", "count", "type", "no_source",
])
def test_cdc_rejects_unproven_measurements_even_with_matching_digest(problem):
    now = datetime.now(UTC)
    payload = _approved_evidence(Metrics(2, 11, 30, 2, 3, 7, 700), now=now)
    source = payload["source"]
    day = payload["daily_metrics"][2]
    if problem == "restamped":
        payload = _approved_evidence(Metrics(2, 11, 30, 2, 3, 7, 700), now=now - timedelta(days=30))
        payload["measured_at"] = payload["review"]["reviewed_at"] = now.isoformat()
    elif problem == "missing":
        payload.pop("daily_metrics")
    elif problem == "gap":
        day["window_start"] = payload["daily_metrics"][1]["window_start"]
    elif problem == "sparse":
        day["sample_count"] = 99
        payload["metrics"]["sample_count"] = 699
    elif problem == "alternate":
        day.update(p99_seconds=3, read_pool_cpu_percent=90)
    elif problem == "count":
        payload["metrics"]["sample_count"] = 701
    elif problem == "type":
        payload["hard_triggers"]["p99_sustained"] = 1
    else:
        source = None
    with pytest.raises(ValueError):
        verify_evidence(payload, evidence_sha256(payload), now=now, expected_source=source)


@pytest.fixture
def cdc_connection(monkeypatch):
    for key, value in environment().items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("CDC_RUN_ID", "a" * 32)
    monkeypatch.setenv("CDC_PREPARE_MODE", "fresh")
    connection = Mock()
    connection.cursor.return_value.fetchall.return_value = [("public", "analytics_export_events")]
    return connection


@pytest.mark.parametrize("existing", [
    (None, ("pgoutput", False, True, "1/AB")),
    (("", False), None),
    (("previous", False), ("pgoutput", True, True, "1/AB")),
    (("previous", False), ("pgoutput", False, False, "1/AB")),
])
def test_prepare_never_adopts_existing_publication_or_slot(cdc_connection, existing):
    cursor = cdc_connection.cursor()
    cursor.fetchone.side_effect = [("on",), *existing]
    with pytest.raises(RuntimeError):
        cdc_database.prepare(cdc_connection)
    assert "CREATE" not in str(cursor.execute.call_args_list)
    assert "DROP" not in str(cursor.execute.call_args_list)
    cdc_connection.rollback.assert_called_once()


def test_partial_preparation_reports_without_claiming_ownership(cdc_connection):
    cursor = cdc_connection.cursor()
    cursor.fetchone.side_effect = [("on",), None, None, ("1/AB",), None, None]
    with pytest.raises(RuntimeError, match="unconfirmed"):
        cdc_database.prepare(cdc_connection)
    assert "CREATE PUBLICATION" in str(cursor.execute.call_args_list)
    assert "DROP" not in str(cursor.execute.call_args_list)


def test_cleanup_requires_matching_run_slot_position_and_absent_readback(cdc_connection):
    cursor = cdc_connection.cursor()
    marker = "cdc:" + "a" * 32 + ":productivity_analytics_export_slot:1/AB"
    pub = (marker, False)
    slot = ("pgoutput", False, True, "1/AB")
    cursor.fetchone.side_effect = [("on",), None, None, ("1/AB",), pub, slot]
    cdc_database.prepare(cdc_connection)
    for other in (
        (("unowned", False), slot), (pub, (*slot[:3], "1/BC")), (None, slot),
        (pub, ("pgoutput", True, True, "1/AB")),
    ):
        cursor.fetchone.side_effect = other
        with pytest.raises(RuntimeError):
            cdc_database.cleanup(cdc_connection)
        assert "DROP" not in str(cursor.execute.call_args_list)
        assert "pg_drop_replication_slot" not in str(cursor.execute.call_args_list)
    cursor.fetchone.side_effect = [pub, slot, None, None]
    cdc_database.cleanup(cdc_connection)
    assert "DROP PUBLICATION" in str(cursor.execute.call_args_list)
    assert "pg_drop_replication_slot" in str(cursor.execute.call_args_list)


@pytest.mark.parametrize("case", [
    "valid", "owner", "label", "state", "stream", "source", "destination", "dataset",
    "slot", "publication", "table", "exclude", "rules", "backfill",
])
def test_stream_readback_requires_exact_reviewed_bindings(case):
    env = dict(environment(), DATASTREAM_LOCATION="us-central1", DATASTREAM_STREAM="stream",
               DATASTREAM_SOURCE_PROFILE="src", DATASTREAM_DESTINATION_PROFILE="dst")
    contract = build_contract(env)
    parent = "projects/example-project/locations/us-central1"
    owner = "a" * 32
    stream = {
        "name": f"{parent}/streams/stream", "state": "PAUSED", "labels": {"cdc_run": owner},
        "sourceConfig": {
            "sourceConnectionProfile": f"{parent}/connectionProfiles/src",
            "postgresqlSourceConfig": contract["source"],
        },
        "destinationConfig": {
            "destinationConnectionProfile": f"{parent}/connectionProfiles/dst",
            "bigqueryDestinationConfig": contract["destination"],
        },
        "ruleSets": contract["rules"], "backfillAll": {},
    }
    if case == "valid":
        verify_resource(env, stream, "PAUSED", owner)
        return
    edits = {
        "owner": (stream["labels"], "cdc_run", "b" * 32),
        "label": (stream, "labels", {}),
        "state": (stream, "state", "RUNNING"),
        "stream": (stream, "name", f"{parent}/streams/other"),
        "source": (stream["sourceConfig"], "sourceConnectionProfile", "other"),
        "destination": (stream["destinationConfig"], "destinationConnectionProfile", "other"),
        "dataset": (contract["destination"]["singleTargetDataset"], "datasetId", "other"),
        "slot": (contract["source"], "replicationSlot", "other"),
        "publication": (contract["source"], "publication", "other"),
        "table": (contract["source"], "includeObjects", {}),
        "exclude": (contract["source"], "excludeObjects", {}),
        "rules": (stream, "ruleSets", []),
        "backfill": (stream, "backfillNone", {}),
    }
    target, field, value = edits[case]
    target[field] = value
    with pytest.raises((KeyError, ValueError)):
        verify_resource(env, stream, "PAUSED", owner)


def test_profile_readback_checks_endpoint_and_destination():
    env = dict(environment(), DATASTREAM_LOCATION="us-central1", DATASTREAM_DB_HOST="10.0.0.5",
               DATASTREAM_DB_PORT="5432", ALLOYDB_DATABASE="app", CDC_DB_USER="cdc",
               DATASTREAM_SOURCE_PROFILE="src", DATASTREAM_DESTINATION_PROFILE="dst",
               DATASTREAM_PRIVATE_CONNECTION="pc")
    parent = "projects/example-project/locations/us-central1"
    profile = dict(hostname="10.0.0.5", port=5432, database="app", username="cdc")
    src = dict(name=f"{parent}/connectionProfiles/src", postgresqlProfile=profile,
               privateConnectivity={"privateConnection": f"{parent}/privateConnections/pc"})
    dst = dict(name=f"{parent}/connectionProfiles/dst", bigqueryProfile={})
    verify_resource(env, src, "source", "")
    verify_resource(env, dst, "destination", "")
    for key in profile:
        with pytest.raises(ValueError):
            bad = dict(src, postgresqlProfile=profile | {key: "other"})
            verify_resource(env, bad, "source", "")
    with pytest.raises(ValueError):
        verify_resource(env, dict(dst, name="other"), "destination", "")
    with pytest.raises(ValueError):
        bad = dict(src, privateConnectivity={"privateConnection": "x"})
        verify_resource(env, bad, "source", "")


@pytest.mark.parametrize("case", [
    "valid", "empty", "missing", "foreign", "wrong_slot", "rewind", "changed", "malformed",
    "scope", "missing_position",
])
def test_resume_requires_verified_publication_owner_and_slot(cdc_connection, monkeypatch, case):
    cursor = cdc_connection.cursor()
    monkeypatch.setenv("CDC_PREPARE_MODE", "existing")
    lsn = "1/AC"
    if case != "missing_position":
        monkeypatch.setenv("CDC_RESUME_LSN", lsn)
    marker = "cdc:" + "a" * 32 + ":productivity_analytics_export_slot:1/AB"
    marker = {
        "empty": "", "missing": None, "foreign": marker.replace("a" * 32, "b" * 32),
        "wrong_slot": marker.replace("_slot", "_other"), "rewind": marker.replace("AB", "FF"),
        "malformed": marker + "-invalid",
    }.get(case, marker)
    pub = (marker, case == "scope")
    slot = ("pgoutput", False, True, "1/AD" if case == "changed" else lsn)
    cursor.fetchone.side_effect = [("on",), pub, slot]
    if case == "valid":
        cdc_database.prepare(cdc_connection)
        cdc_connection.commit.assert_called_once()
    else:
        with pytest.raises(RuntimeError):
            cdc_database.prepare(cdc_connection)
        cdc_connection.rollback.assert_called_once()
        cdc_connection.commit.assert_not_called()
    assert all(verb not in str(cursor.execute.call_args_list) for verb in ("CREATE", "DROP"))


def test_datastream_setup_distinguishes_absence_and_protects_unowned_resources(tmp_path):
    import os
    import shutil
    import subprocess
    from pathlib import Path

    bash = shutil.which("bash")
    if os.name == "nt":
        bash = shutil.which(str(Path(os.environ["ProgramFiles"]) / "Git/bin/bash.exe"))
    assert bash is not None
    source = (Path(__file__).resolve().parents[1] / "setup/datastream_setup.sh").read_text(
        encoding="utf-8"
    )
    body = source.split('common.sh"\n', 1)[1]
    preamble = r"""
set -euo pipefail
export TMPDIR="$PWD"
SCRIPT_DIR=fixture
PROJECT_ID=test-project REGION=us-central1 VPC_NETWORK=vpc
DATASTREAM_LOCATION=us-central1 DATASTREAM_DB_HOST=10.0.0.5 DATASTREAM_DB_PORT=5432
DATASTREAM_PEERING_CIDR=10.30.0.0/29 ALLOYDB_DATABASE=app
DATASTREAM_PRIVATE_CONNECTION=pc DATASTREAM_SOURCE_PROFILE=src
DATASTREAM_DESTINATION_PROFILE=dst DATASTREAM_STREAM=stream
CDC_DB_SECRET=cdc-secret CDC_DB_PASSWORD=synthetic CDC_DB_USER=cdc_user
MIGRATION_JOB_NAME=migrate ENABLE_DATASTREAM=true ANALYTICS_ALLOYDB_INSTANCE=primary
DATASTREAM_PUBLICATION=pub DATASTREAM_REPLICATION_SLOT=replication_slot
CDC_PROVISION_ACK=I_ACKNOWLEDGE_CDC_PROVISIONING_COST
CDC_START_ACK=I_ACKNOWLEDGE_CDC_ACTIVATION_COST
CDC_TRIGGER_EVIDENCE_PATH=ev.json
CDC_TRIGGER_EVIDENCE_SHA256=0000000000000000000000000000000000000000000000000000000000000000
PYTHON_BIN=python_stub
require_cloud_approval() { :; }
ensure_secret_from_env() { :; }
secret_version() { echo 1; }
python_stub() {
  echo "python $*" >>calls
  if [[ "$1" == "-c" ]]; then echo aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa; fi
  if [[ "${2:-}" == "--database-scope" ]]; then printf '%064d\n' 1; fi
  if [[ "${2:-}" == "--verify" ]]; then
    cat >/dev/null
    [[ "$3" != "${DRIFT:-none}" && "${OWNER:-}" != "foreign" ]] || return 1
    if [[ "${LATE_DRIFT:-}" == true && -e prepared ]]; then return 1; fi
  fi
}
gcloud() {
  echo "gcloud $*" >>calls
  case "$1 $2 $3" in
    "services enable datastream.googleapis.com"|"secrets add-iam-policy-binding "*) return 0 ;;
    "projects describe test-project") echo 12345 ;;
    "run jobs execute") : >prepared; [[ "$*" != *"${JOB_FAILURE:-none}"* ]] ;;
    "datastream streams describe")
      if [[ "${DESC_MODE:-absent}" == "mixed" ]]; then
        echo "PERMISSION_DENIED: stream does not exist or access denied" >&2; return 1
      elif [[ "${DESC_MODE:-absent}" == "perm" ]]; then
        echo "PERMISSION_DENIED: caller lacks datastream.streams.get" >&2; return 1
      elif [[ "${DESC_MODE:-absent}" == "exists" ]]; then
        if [[ "$*" == *"--format=value(state)"* ]]; then echo "${STREAM_STATE:-CREATED}"; fi
        return 0
      elif [[ "${DESC_MODE:-absent}" == "absent_then_fail_readback" ]]; then
        if [[ -e created_flag ]]; then
          echo "UNAVAILABLE: backend timeout" >&2; return 1
        fi
        echo "NOT_FOUND: stream was not found" >&2; return 1
      elif [[ "${DESC_MODE:-absent}" == "absent_then_exists" ]]; then
        if [[ -e created_flag ]]; then
          if [[ "$*" == *"--format=value(labels.cdc_run)"* ]]; then
            echo "${OWNER:-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa}"
          elif [[ "$*" == *"--format=value(state)"* ]]; then
            if [[ -e running ]]; then echo "RUNNING"; else echo "CREATED"; fi
          fi
          return 0
        fi
        echo "NOT_FOUND: stream was not found" >&2; return 1
      fi
      echo "NOT_FOUND: stream was not found" >&2; return 1 ;;
    "datastream streams create")
      if [[ "${CREATE_FAIL:-false}" == "true" ]]; then
        echo "DEADLINE_EXCEEDED: interrupted" >&2; return 1
      fi
      : >created_flag; return 0 ;;
    "datastream streams update")
      if [[ "${UPDATE_FAIL:-false}" == "true" ]]; then return 1; fi
      : > running; return 0 ;;
    "datastream streams delete")
      if [[ "${DELETE_MODE:-}" == "fail" ]]; then return 1; fi
      if [[ "${DELETE_MODE:-}" == "succeed" ]]; then rm -f created_flag; fi
      return 0 ;;
    "datastream private-connections describe"|"datastream connection-profiles describe")
      if [[ "$*" == *"--format=json"* ]]; then echo '{}'; return 0; fi
      if [[ "${PROV_FAIL:-false}" == "true" ]]; then
        echo "UNAVAILABLE: inspection failed" >&2; return 1
      fi
      echo "NOT_FOUND: resource was not found" >&2; return 1 ;;
    "datastream private-connections create"|"datastream connection-profiles create")
      return 0 ;;
    *) return 99 ;;
  esac
}
"""

    def run_case(subdir: str, action: str, **env_extra: str):
        work = tmp_path / subdir
        work.mkdir()
        proc = subprocess.run(
            [bash, "--noprofile", "--norc", "-s", "--", action],
            input=preamble + "\n" + body,
            cwd=work, text=True, capture_output=True, timeout=30,
            env={"PATH": "/usr/bin:/bin", **env_extra},
        )
        log = (work / "calls").read_text() if (work / "calls").exists() else ""
        return proc, log

    # 1. Failed inspection never triggers create or delete in provision or start.
    p, log = run_case("prov_fail", "provision", PROV_FAIL="true")
    assert p.returncode != 0 and "create" not in log
    p, log = run_case("start_perm", "start", DESC_MODE="perm")
    assert p.returncode != 0 and "streams create" not in log and "streams delete" not in log

    assert "cdc-prepare" not in log
    assert "--expected-source=test-project/us-central1/primary" in log
    p, log = run_case("mixed", "start", DESC_MODE="mixed")
    assert p.returncode != 0 and "cdc-prepare" not in log
    p, log = run_case("prepare_fail", "start", JOB_FAILURE="cdc-prepare")
    assert p.returncode != 0 and "streams create" not in log and "cdc-cleanup" not in log
    assert "publication=pub slot=replication_slot" in p.stderr

    # 2. Interrupted creation never deletes unknown/shared stream or runs cdc-cleanup.
    p, log = run_case("interrupted", "start", DESC_MODE="absent", CREATE_FAIL="true")
    assert p.returncode != 0 and "streams delete" not in log and "cdc-cleanup" not in log
    assert "uncertain" in p.stderr

    # 3. Readback failure refuses ownership and does not delete.
    p, log = run_case("readback_fail", "start", DESC_MODE="absent_then_fail_readback")
    assert p.returncode != 0 and "streams delete" not in log and "cdc-cleanup" not in log

    # 4. Pre-existing stream failure never deletes shared stream.
    resume = dict(DESC_MODE="exists", CDC_RESUME_RUN_ID="b" * 32, CDC_RESUME_LSN="1/BC")
    p, log = run_case("no_owner", "start", DESC_MODE="exists")
    assert p.returncode != 0 and "cdc-prepare" not in log
    p, log = run_case("missing", "start", **(resume | {"DESC_MODE": "absent"}))
    assert p.returncode != 0 and "cdc-prepare" not in log
    for kind in ("source", "destination", "CREATED"):
        p, log = run_case(kind, "start", DRIFT=kind, **resume)
        assert p.returncode != 0 and "cdc-prepare" not in log and "streams update" not in log
    p, log = run_case("late_drift", "start", LATE_DRIFT="true", **resume)
    assert p.returncode != 0 and "cdc-prepare" in log and "streams update" not in log
    p, log = run_case("resumed", "start", STREAM_STATE="PAUSED", **resume)
    assert p.returncode == 0 and "CDC_RUN_ID=" + "b" * 32 in log and "CDC_RESUME_LSN=1/BC" in log
    assert log.count("--verify PAUSED") == 2 and "--verify RUNNING" in log
    p, log = run_case("preexisting", "start", UPDATE_FAIL="true", **resume)
    assert p.returncode != 0 and "streams create" not in log and "streams delete" not in log

    assert "CDC_PREPARE_MODE=existing" in log and "cdc-cleanup" not in log
    p, log = run_case("unowned", "start", DESC_MODE="absent_then_exists", OWNER="foreign")
    assert p.returncode != 0 and "streams delete" not in log and "cdc-cleanup" not in log

    # 5. Confirmed owned stream rolls back stream delete on update failure without blind cleanup.
    p, log = run_case("owned_rollback", "start", DESC_MODE="absent_then_exists", UPDATE_FAIL="true")
    assert p.returncode != 0 and "streams delete stream" in log and "cdc-cleanup" not in log
    assert "[HOLD]" in p.stderr
    for mode, failure in (("fail", "none"), ("succeed", "cdc-cleanup"), ("succeed", "none")):
        p, log = run_case(
            mode + failure, "start", DESC_MODE="absent_then_exists", UPDATE_FAIL="true",
            DELETE_MODE=mode, JOB_FAILURE=failure,
        )
        assert p.returncode != 0
        assert ("cdc-cleanup" in log) == (mode == "succeed")
        assert ("[HOLD]" in p.stderr) == (mode == "fail" or failure != "none")
    p, log = run_case("activated", "start", DESC_MODE="absent_then_exists")
    assert p.returncode == 0 and "CDC_PREPARE_MODE=fresh" in log and "cdc-cleanup" not in log
    assert log.index("streams describe") < log.index("cdc-prepare")


def test_native_tvf_uses_local_boundaries_and_counts_supported_events_only(monkeypatch):
    monkeypatch.setenv("DEFAULT_TIMEZONE", "America/New_York")
    sql = native_bigquery_setup.native_tvf_sql("test", "analytics", "events", "report", 730)
    assert "DATE(occurred_at, 'America/New_York')" in sql
    assert "'personal_v1:America/New_York' AS reporting_contract" in sql
    assert "occurred_at >= TIMESTAMP(p_start_date, 'America/New_York')" in sql
    assert "TIMESTAMP(DATE_ADD(p_end_date, INTERVAL 1 DAY), 'America/New_York')" in sql
    assert "INTERVAL 90 DAY" in sql
    assert "tenant_token = p_tenant_token" in sql and "subject_token = p_subject_token" in sql
    assert "AND NOT is_synthetic" in sql and "AND event_type IN (" in sql
    assert "completion_rate" not in sql
    monkeypatch.setenv("DEFAULT_TIMEZONE", "missing-zone")
    with pytest.raises(ValueError, match="IANA"):
        native_bigquery_setup.native_tvf_sql("test", "analytics", "events", "report", 730)


@pytest.fixture
def comparison(monkeypatch, approved_operation):
    start = datetime.now(UTC).date() - timedelta(days=4)
    end = start + timedelta(days=1)
    for key, value in {
        "CLOUD_OPERATION_ACTIVE": "true", "ENABLE_BILLABLE_OPERATIONS": "true",
        "BILLING_ACK": "I_ACKNOWLEDGE_GCP_CHARGES",
        "CLOUD_APPROVED_PROJECT": "test-project", "CLOUD_APPROVED_ACTION": "cdc-reconcile",
        "CLOUD_OPERATION_TARGET": f"{start}/{end}",
        "ENABLE_DATASTREAM": "true",
        "LOAD_TEST_SUBJECT_ID": str(uuid4()), "LOAD_TEST_TENANT_ID": str(uuid4()),
        "BIGQUERY_NATIVE_TABLE": "events", "CDC_ACCEPT_COUNTS_ONLY": "true",
    }.items():
        monkeypatch.setenv(key, value)
    event = {
        "reporting_contract": "personal_v1:Asia/Kolkata",
        "period": start.isoformat(), "tasks_created": 1, "tasks_completed": 3,
        "notes_created": 0, "events_scheduled": 2,
    }
    cohort = {
        "total_tasks": 1, "completed_tasks": 0, "pending_tasks": 1,
        "in_progress_tasks": 0, "completion_rate": 0.0,
    }
    client = Mock()
    client.query.side_effect = [
        SimpleNamespace(result=Mock(return_value=[event | cohort])),
        SimpleNamespace(result=Mock(return_value=[event])),
    ]
    monkeypatch.setattr(cdc_reconcile.bigquery, "Client", lambda project: client)
    return cdc_reconcile.reconcile(start, end), client


def test_reconciliation_requires_a_current_nonempty_exact_match(comparison):
    payload, client = comparison
    assert payload["matched"] and payload["task_cohorts_compared"] is False
    assert payload["scope"] == "personal_daily_event_counts"
    assert payload["reporting_timezone"] == "Asia/Kolkata"
    assert client.query.call_count == 2
    for call in client.query.call_args_list:
        config = call.kwargs["job_config"]
        assert call.kwargs["job_retry"] is None
        assert config.use_query_cache is False
        assert int(config.job_timeout_ms) == 30000
        assert config.maximum_bytes_billed == 1073741824
    assert "@tenant_token, @subject_token" in client.query.call_args_list[-1].args[0]
    verify_reconciliation(payload, reconciliation_sha256(payload))
    payload["matched"] = False
    with pytest.raises(ValueError, match="checksum"):
        verify_reconciliation(payload, reconciliation_sha256({**payload, "matched": True}))


@pytest.mark.parametrize("changes", [
    {"schema_version": 1}, {"matched": False}, {"native_row_count": 0},
    {"native_row_count": True}, {"federated_row_count": 2},
    {"native_digest": None, "federated_digest": None}, {"native_digest": "a" * 64},
    {"task_cohorts_compared": True}, {"event_counts": []},
    {"measured_at": (datetime.now(UTC) - timedelta(days=2)).isoformat()},
])
def test_reconciliation_rejects_unsupported_scope_or_inexact_evidence(comparison, changes):
    payload, _ = comparison
    payload.update(changes)
    with pytest.raises(ValueError):
        verify_reconciliation(payload, reconciliation_sha256(payload))


def test_native_cutover_requires_opt_in_and_matching_scope(monkeypatch, comparison):
    payload, _ = comparison
    digest = reconciliation_sha256(payload)
    monkeypatch.delenv("CDC_ACCEPT_COUNTS_ONLY")
    with pytest.raises(ValueError, match="CDC_ACCEPT_COUNTS_ONLY"):
        verify_reconciliation(payload, digest)
    monkeypatch.setenv("CDC_ACCEPT_COUNTS_ONLY", "true")
    monkeypatch.setenv("LOAD_TEST_SUBJECT_ID", str(uuid4()))
    with pytest.raises(ValueError, match="scope"):
        verify_reconciliation(payload, digest)


@pytest.mark.parametrize("name,value", [
    ("ANALYTICS_SCAN_BYTES_PER_DAY", "536870913"),
    ("ANALYTICS_QUERY_TIMEOUT_SECONDS", "301"), ("ANALYTICS_MAX_BYTES_BILLED", "0"),
    ("BIGQUERY_NATIVE_TVF", "unsafe-name"), ("LOAD_TEST_SUBJECT_ID", "unverified"),
])
def test_invalid_comparison_never_submits_even_the_first_job(monkeypatch, name, value):
    monkeypatch.setenv("LOAD_TEST_SUBJECT_ID", str(uuid4()))
    monkeypatch.setenv("LOAD_TEST_TENANT_ID", str(uuid4()))
    monkeypatch.setenv("BIGQUERY_NATIVE_TABLE", "events")
    monkeypatch.setenv(name, value)
    refused = Mock(side_effect=AssertionError("unexpected provider I/O"))
    monkeypatch.setattr(cdc_reconcile.bigquery, "Client", refused)
    end = datetime.now(UTC).date()
    with pytest.raises(ValueError):
        cdc_reconcile.reconcile(end - timedelta(days=1), end)
    refused.assert_not_called()


def test_comparison_of_two_empty_sources_cannot_authorize_cutover(comparison):
    baseline, client = comparison
    client.query.side_effect = [SimpleNamespace(result=Mock(return_value=[])) for _ in range(2)]
    start = datetime.fromisoformat(baseline["start_date"]).date()
    empty = cdc_reconcile.reconcile(start, start + timedelta(days=1))
    assert empty["matched"] is False
    with pytest.raises(ValueError, match="non-empty"):
        verify_reconciliation(empty, reconciliation_sha256(empty))
    empty.update(matched=True, federated_row_count=1, native_row_count=1)
    with pytest.raises(ValueError, match="digest"):
        verify_reconciliation(empty, reconciliation_sha256(empty))


def test_changed_scan_allowance_invalidates_old_reconciliation(monkeypatch, comparison):
    payload, _ = comparison
    monkeypatch.setenv("ANALYTICS_SCAN_BYTES_PER_DAY", "100")
    with pytest.raises(ValueError, match="scope"):
        verify_reconciliation(payload, reconciliation_sha256(payload))
