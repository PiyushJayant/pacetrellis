"""Offline candidate and recovery evidence gates using the actual evidence templates."""

import hashlib
import json
import sys
from datetime import UTC, datetime, timedelta

import pytest

from setup import candidate_probe, dr_contract, runtime_release

SHA = "a" * 40
REVISION = "assistant-00001"


@pytest.fixture
def reports(tmp_path, monkeypatch):
    for key, value in {
        "GOOGLE_CLOUD_PROJECT": "test",
        "REGION": "us-central1",
        "AR_REPO": "registry",
        "ASSISTANT_SERVICE_NAME": "assistant",
        "TOOLBOX_SERVICE_NAME": "toolbox",
        "MIGRATION_JOB_NAME": "migrate",
        "ALLOYDB_CLUSTER": "source",
        "ALLOYDB_INSTANCE": "primary",
        "DR_RESTORE_CLUSTER": "source-dr-restore",
        "DR_RESTORE_INSTANCE": "restored",
        "DR_RESULT_OPERATION": "pitr_restore",
        "DR_OPERATION_ID": "private-dr-id",
        "DR_MEASURED_RTO_SECONDS": "900",
        "DR_MEASURED_RPO_SECONDS": "300",
        "DR_RECOVERY_VERIFIED": "true",
        "PROBE_MAX_READ_LATENCY_MS": "2000",
        "DR_RTO_TARGET_SECONDS": "900",
        "DR_RPO_TARGET_SECONDS": "300",
    }.items():
        monkeypatch.setenv(key, value)
    plan = dr_contract.DrPlan(
        "test",
        "us-central1",
        "source",
        "primary",
        "source-dr-restore",
        "restored",
        "",
        900,
        300,
    )
    restore = dr_contract.result_evidence(plan, commit=SHA)
    probe = candidate_probe.probe()
    monkeypatch.setattr(candidate_probe, "ROOT", tmp_path)
    manifest = tmp_path / "release-manifest.txt"
    names = ("assistant", "toolbox", "migrate", "toolbox-dispatch")
    images = "".join(
        f"us-central1-docker.pkg.dev/test/registry/{name}@sha256:{i:064x}\n"
        for i, name in enumerate(names, start=1)
    )
    manifest.write_text(f"{SHA}\n{images}", newline="\n")
    probe.update(
        mode="execute",
        passed=True,
        candidate_revision=REVISION,
        release_sha=SHA,
        release_manifest_sha256=hashlib.sha256(manifest.read_bytes()).hexdigest(),
        cloud_accessed=True,
        checks=[
            dict(path=path, status=200, valid=True, latency_ms=2000.0)
            for path in candidate_probe.PATHS
        ],
    )
    probe_path, restore_path = tmp_path / "probe.json", tmp_path / "private-dr-id.json"
    probe_path.write_text(json.dumps(probe))
    restore_path.write_text(json.dumps(restore))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "runtime_release",
            "--probe",
            str(probe_path),
            "--restore",
            str(restore_path),
            "--revision",
            REVISION,
            "--commit",
            SHA,
        ],
    )
    return {"probe": (probe_path, probe), "restore": (restore_path, restore)}


def check(capsys, cause):
    if cause is None:
        runtime_release.main()
    else:
        with pytest.raises(SystemExit) as stop:
            runtime_release.main()
        assert stop.value.code != 0
    output = capsys.readouterr()
    assert not output.err and "private-dr-id" not in output.out
    assert json.loads(output.out) == {
        "schema_version": 1,
        "evidence_type": "runtime_release_gate",
        "passed": cause is None,
        "failure": cause,
        "cloud_accessed": False,
        "cloud_change_performed": False,
    }


def test_accepted_only_for_current_release_and_measured_restore(reports, capsys, monkeypatch):
    monkeypatch.setenv("MONITORING_P95_LATENCY_MS", "1")
    check(capsys, None)


@pytest.mark.parametrize("limit", ["1999", "5001", "", "0"])
def test_release_requires_valid_per_read_limit(reports, capsys, monkeypatch, limit):
    monkeypatch.setenv("MONITORING_P95_LATENCY_MS", "6000")
    monkeypatch.setenv("PROBE_MAX_READ_LATENCY_MS", limit)
    check(capsys, "probe")


@pytest.mark.parametrize("ending", [b"", b"\r\n", b"\r", b"\v", b"\n\n"])
def test_rejects_noncanonical_manifest_even_with_matching_hash(reports, capsys, tmp_path, ending):
    path = tmp_path / "release-manifest.txt"
    original = path.read_bytes()
    assert original.endswith(b"\n") and b"\r" not in original
    changed = original[:-1] + ending
    path.write_bytes(changed)
    probe_path, probe = reports["probe"]
    probe["release_manifest_sha256"] = hashlib.sha256(changed).hexdigest()
    probe_path.write_text(json.dumps(probe))
    check(capsys, "probe")


@pytest.mark.parametrize("image", [1, 2, 3, 4])
def test_rejects_change_to_any_pinned_image_at_same_commit(reports, capsys, tmp_path, image):
    path = tmp_path / "release-manifest.txt"
    original = path.read_text()
    path.write_text(original.replace(f"sha256:{image:064x}", f"sha256:{99:064x}"), newline="\n")
    check(capsys, "probe")


@pytest.mark.parametrize("drift", ["project", "region", "registry", "missing", "legacy"])
def test_rejects_wrong_scope_even_if_manifest_and_probe_agree(reports, tmp_path, capsys, drift):
    manifest = tmp_path / "release-manifest.txt"
    probe_path, probe = reports["probe"]
    if drift == "missing":
        manifest.unlink()
    elif drift == "legacy":
        probe.pop("release_manifest_sha256")
        probe["paths"] = probe["paths"][:3]
        probe["checks"] = probe["checks"][:3]
    else:
        original = {"project": "/test/", "region": "us-central1", "registry": "/registry/"}
        changed = manifest.read_text().replace(original[drift], "/different/")
        manifest.write_text(changed, newline="\n")
        probe["release_manifest_sha256"] = hashlib.sha256(manifest.read_bytes()).hexdigest()
    probe_path.write_text(json.dumps(probe))
    check(capsys, "probe")


@pytest.mark.parametrize(
    "source,field,value",
    [
        ("probe", "schema_version", True),
        ("probe", "unreviewed", "private-dr-id"),
        ("probe", "checks.0.unreviewed", "private-dr-id"),
        ("probe", "cloud_change_performed", 0),
        ("probe", "latency_limit_ms", 2000.0),
        ("probe", "schema_version", 1),
        ("probe", "release_sha", "b" * 40),
        ("probe", "release_manifest_sha256", "0" * 64),
        ("probe", "candidate_revision", "assistant-00002"),
        ("probe", "migration_manifest_sha256", "e" * 64),
        ("probe", "mode", "plan"),
        ("probe", "failure", "latency"),
        ("probe", "passed", 1),
        ("probe", "cloud_accessed", False),
        ("probe", "latency_limit_ms", 5001),
        ("probe", "checks", []),
        ("probe", "checks.0.status", 401),
        ("probe", "checks.0.status", 200.0),
        ("probe", "checks.1.path", candidate_probe.PATHS[0]),
        ("probe", "checks.1.valid", "true"),
        ("probe", "checks.2.latency_ms", 2000.1),
        ("probe", "checks.2.latency_ms", -1),
        ("probe", "checks.2.latency_ms", True),
        ("probe", "checks.2.latency_ms", float("nan")),
        ("probe", "checks.2.latency_ms", float("inf")),
        ("probe", "checks.3.status", 403),
        ("probe", "checks.4.valid", False),
        ("restore", "evidence_type", "disaster_recovery_plan"),
        ("restore", "unreviewed", "private-dr-id"),
        ("restore", "targets.unreviewed", "private-dr-id"),
        ("restore", "targets.rpo_seconds", 300.0),
        ("restore", "schema_version", 1),
        ("restore", "release_sha", "c" * 40),
        ("restore", "release_sha", None),
        ("restore", "project", "other"),
        ("restore", "region", "asia-south1"),
        ("restore", "source_cluster", "another"),
        ("restore", "source_instance", "standby"),
        ("restore", "restore_cluster", "source"),
        ("restore", "restore_instance", "standby"),
        ("restore", "operation", "ha_failover"),
        ("restore", "operation_id", "  "),
        ("restore", "recovery_verified", 1),
        ("restore", "status", "fail"),
        ("restore", "violations", ["rto"]),
        ("restore", "targets.rto_seconds", 901),
        ("restore", "targets.rpo_seconds", 301),
        ("restore", "targets.rpo_seconds", 299),
        ("restore", "measured_rto_seconds", 901),
        ("restore", "measured_rpo_seconds", float("inf")),
        ("restore", "measured_rto_seconds", False),
        ("restore", "measured_rpo_seconds", -1),
    ],
)
def test_disallow_invalid_evidence(reports, capsys, source, field, value):
    path, document = reports[source]
    parts = field.split(".")
    obj = document
    for part in parts[:-1]:
        obj = obj[int(part) if isinstance(obj, list) else part]
    obj[parts[-1]] = value
    path.write_text(json.dumps(document))
    check(capsys, source)


@pytest.mark.parametrize("source", ["probe", "restore"])
def test_all_producer_fields_are_required(reports, capsys, source):
    path, original = reports[source]
    for field in original:
        path.write_text(json.dumps({k: v for k, v in original.items() if k != field}))
        check(capsys, source)
    nested = original["checks"][0] if source == "probe" else original["targets"]
    for field in list(nested):
        saved = nested.pop(field)
        path.write_text(json.dumps(original))
        check(capsys, source)
        nested[field] = saved


@pytest.mark.parametrize("kind,max_age", [("probe", 3600), ("restore", 30 * 86400)])
def test_age_limits_and_future_timestamps(reports, capsys, kind, max_age):
    path, document = reports[kind]
    now = datetime.now(UTC)
    for stamp in (
        now - timedelta(seconds=max_age + 1),
        now + timedelta(minutes=1),
        now.replace(tzinfo=None),
    ):
        document["generated_at"] = stamp.isoformat()
        path.write_text(json.dumps(document))
        check(capsys, kind)


def test_missing_file_malformed_input_or_duplicate_field(reports, capsys):
    path, document = reports["restore"]
    path.unlink()
    check(capsys, "restore")
    path.write_text("private-dr-id")
    check(capsys, "restore")
    path.write_text('{"status":"fail",' + json.dumps(document)[1:])
    check(capsys, "restore")


def test_bad_arguments_never_echo_untrusted_values(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["runtime_release", "--private-dr-id"])
    check(capsys, "arguments")
