"""Synthetic evidence for a read-only release rehearsal. No live credentials or SDK."""

import hashlib
import json
import sys
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from test_runtime_release import REVISION, SHA, reports  # noqa: F401

from setup import load_inventory, load_test, rollout

BASE = "b" * 40
NOW = datetime.now(UTC)
TARGETS = {
    "assistant": "assistant", "worker": "worker", "toolbox": "toolbox",
    "dispatch-toolbox": "toolbox-dispatch", "reporting": "test.analytics.trends",
}
IMAGES = {"assistant": 1, "toolbox": 2, "worker": 1, "dispatch-toolbox": 4}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def record(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return digest(path)


def image(name, number):
    repository = "assistant" if name == "worker" else TARGETS[name]
    return f"us-central1-docker.pkg.dev/test/registry/{repository}@sha256:{number:064x}"


def build(commit, run):
    return dict(
        release_sha=commit, run_id=run, event="workflow_dispatch", build_action="build",
        workflow=".github/workflows/cloud-validation.yml",
        repository="PiyushJayant/productivity-intelligence-platform", conclusion="success",
    )


@pytest.fixture
def bundle(monkeypatch, tmp_path, reports):  # noqa: F811
    monkeypatch.setenv("WORKER_SERVICE_NAME", "worker")
    monkeypatch.setenv("DISPATCH_SCHEDULER_NAME", "scan")
    monkeypatch.setenv("DISPATCH_QUEUE", "workflow")
    monkeypatch.setenv("BIGQUERY_DATASET", "analytics")
    monkeypatch.setenv("BIGQUERY_ANALYTICS_PROCEDURE", "trends")
    monkeypatch.setenv("DEFAULT_TIMEZONE", "Asia/Kolkata")
    private_restore, _ = reports["restore"]
    (tmp_path / "restore.json").write_bytes(private_restore.read_bytes())
    (tmp_path / "prior.sql").write_text(
        "CREATE OR REPLACE PROCEDURE `test.analytics.trends`() BEGIN SELECT 1; END;"
    )

    def prepare(component="assistant", percent=None):
        target = TARGETS[component]
        common = dict(
            schema_version=1, generated_at=NOW.isoformat(), project="test", region="us-central1",
            component=component, target=target,
        )
        baseline = dict(common, evidence_type="rollout_baseline", **build(BASE, 21))
        change = dict(common, evidence_type="rollback", compatible=True)
        if component == "reporting":
            baseline.update(ddl_sha256=digest(tmp_path / "prior.sql"))
            change.update(ddl_sha256="d" * 64)
        else:
            baseline.update(revision=target + "-00000", image=image(component, 9))
            change.update(revision=target + "-00001", image=image(component, IMAGES[component]))
        if component in ("worker", "dispatch-toolbox"):
            change.update(queue_paused=True, scheduler_paused=True, in_flight=0)
        baseline_hash = record(tmp_path / "baseline.json", baseline)
        monkeypatch.setenv("ROLLOUT_BASELINE_SHA256", baseline_hash)
        change["baseline_sha256"] = baseline_hash
        if percent:
            load = load_test.evaluate(
                [2.0] * 94 + [5.0] * 4 + [10.0] * 2, 1, load_test.LoadTestContract(samples=101)
            )
            last_day = NOW.astimezone(ZoneInfo("Asia/Kolkata")).date()
            tenant = "33333333-3333-4333-8333-333333333333"
            subject = "44444444-4444-4444-8444-444444444444"
            run_id = "55555555-5555-4555-8555-555555555555"
            plan = load_inventory.fixture_plan(
                run_id, tenant, subject, last_day - timedelta(days=89), last_day, 1_000_000,
            )
            seed = json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()
            inventory = tmp_path / "seed.json"
            inventory_hash = record(inventory, dict(
                schema_version=1, evidence_type="base_table_inventory",
                generated_at=NOW.isoformat(),
                project="test", region="us-central1", release_sha=SHA, timezone="Asia/Kolkata",
                isolated_owner=True, before_rows=0, plan=plan, observed=plan["expected"],
                seed_sha256=hashlib.sha256(seed).hexdigest(),
            ))
            monkeypatch.setenv("LOAD_TEST_TENANT_ID", tenant)
            monkeypatch.setenv("LOAD_TEST_SUBJECT_ID", subject)
            monkeypatch.setenv("LOAD_TEST_FIXTURE_EVENTS", "1000000")
            monkeypatch.setenv("LOAD_TEST_RANGE_DAYS", "90")
            monkeypatch.setenv("LOAD_INVENTORY_PATH", str(inventory))
            monkeypatch.setenv("LOAD_INVENTORY_SHA256", inventory_hash)
            load.update(
                start_date=(last_day - timedelta(days=89)).isoformat(),
                end_date=last_day.isoformat(),
                project="test", region="us-central1", dataset="analytics", procedure="trends",
                reporting_timezone="Asia/Kolkata", release_sha=SHA,
                inventory_sha256=inventory_hash,
                observed_counts=dict.fromkeys(load_test.EVENT_COUNTS, 250_000),
                fixture_size_verified=True, fixture_events_observed=1_000_000,
                elapsed_seconds=50, peak_concurrency=5,
            )
            history = [5, 25, 100][: [5, 25, 100].index(percent)]
            windows = []
            for idx, value in enumerate(history):
                end = NOW - timedelta(minutes=(len(history) - idx - 1) * 5)
                windows.append(dict(
                    percent=value, started_at=(end - timedelta(minutes=5)).isoformat(),
                    ended_at=end.isoformat(), requests=100, errors=0, critical_incidents=0,
                    p95_ms=2000, p99_ms=5000,
                ))
            current = history[-1] if history else 0
            change.update(
                evidence_type="stage", **build(SHA, 22), percent=percent, windows=windows,
                traffic={baseline["revision"]: 100 - current, REVISION: current},
                probe_sha256=digest(tmp_path / "probe.json"),
                restore_sha256=digest(tmp_path / "restore.json"),
                release_manifest_sha256=digest(tmp_path / "release-manifest.txt"),
                load_sha256=record(tmp_path / "load.json", load),
            )
            removed = dict(tasks=250_000, notes=250_000, events=250_000, activity_events=1_000_000)
            change["load_cleanup_sha256"] = record(tmp_path / "cleanup.json", dict(
                schema_version=1, evidence_type="load_cleanup", run=run_id,
                inventory_sha256=inventory_hash, load_sha256=change["load_sha256"],
                generated_at=datetime.now(UTC).isoformat(),
                removed=removed, remaining=dict.fromkeys(removed, 0), open_jobs=0,
                temporary_paths_remaining=0,
            ))
            change["generated_at"] = datetime.now(UTC).isoformat()
        change_hash = record(tmp_path / "change.json", change)
        monkeypatch.setenv("ROLLOUT_CHANGE_SHA256", change_hash)
        args = [
            "rollout", change["evidence_type"], "--bundle", str(tmp_path),
            "--component", component, "--run-id", "22" if percent else "21",
            "--commit", SHA if percent else BASE,
        ]
        if percent:
            args.extend(["--percent", str(percent)])
        monkeypatch.setattr(sys, "argv", args)
        return change

    return prepare


def run(capsys, *, valid):
    if valid:
        rollout.main()
    else:
        with pytest.raises(SystemExit) as error:
            rollout.main()
        assert error.value.code != 0
    captured = capsys.readouterr()
    assert not captured.err and "private" not in captured.out
    plan = json.loads(captured.out)
    assert plan["valid"] is valid and plan["execution_authorized"] is False
    assert plan["cloud_accessed"] is plan["cloud_change_performed"] is False
    assert plan["requires_cloud_approval"] is True
    return plan


@pytest.mark.parametrize("percent", [5, 25, 100])
def test_exactly_one_stage_with_verified_history(bundle, capsys, percent):
    bundle(percent=percent)
    data = run(capsys, valid=True)
    assert data["traffic"] == {"assistant-00000": 100 - percent, REVISION: percent}
    assert data["release_sha"] == SHA and data["run_id"] == 22
    assert data["target"] == "assistant" and data["image"] == image("assistant", 1)


@pytest.mark.parametrize("component", TARGETS)
def test_independent_rollback_ignores_absent_candidate(bundle, capsys, tmp_path, component):
    bundle(component)
    for name in ("probe.json", "restore.json", "release-manifest.txt"):
        (tmp_path / name).unlink()
    data = run(capsys, valid=True)
    assert data["release_sha"] == BASE and data["run_id"] == 21
    assert data["target"] == TARGETS[component]
    assert set(data["unchanged"]) == set(TARGETS) - {component}
    if component == "reporting":
        assert data["ddl_sha256"] == digest(tmp_path / "prior.sql") and "traffic" not in data
    else:
        assert data["traffic"] == {TARGETS[component] + "-00000": 100}
        assert data["image"] == image(component, 9)


@pytest.mark.parametrize(
    "component,field,value",
    [
        ("worker", "queue_paused", False), ("worker", "scheduler_paused", 1),
        ("dispatch-toolbox", "in_flight", 1), ("dispatch-toolbox", "in_flight", False),
        ("worker", "image", image("toolbox", 1)),
        ("assistant", "component", "worker"), ("toolbox", "target", "toolbox-dispatch"),
        ("assistant", "revision", "assistant-00000"), ("toolbox", "compatible", 1),
        ("assistant", "baseline_sha256", "a" * 64), ("worker", "region", "asia-south1"),
        ("reporting", "target", "test.analytics.other"), ("reporting", "ddl_sha256", "x"),
    ],
)
def test_rollback_denies_unsafe_target(
    bundle, capsys, tmp_path, monkeypatch, component, field, value
):
    change = bundle(component)
    change[field] = value
    monkeypatch.setenv("ROLLOUT_CHANGE_SHA256", record(tmp_path / "change.json", change))
    run(capsys, valid=False)


@pytest.mark.parametrize("file", ["change.json", "baseline.json", "prior.sql"])
def test_independently_trusted_files_cannot_drift(bundle, capsys, tmp_path, file):
    bundle("reporting")
    with (tmp_path / file).open("ab") as target:
        target.write(b" ")
    run(capsys, valid=False)


@pytest.mark.parametrize(
    "field,value",
    [("project", "other"), ("image", image("toolbox", 9)), ("revision", "toolbox-00011"),
     ("run_id", 24), ("release_sha", SHA), ("generated_at", "2000-01-01T00:00:00Z")],
)
def test_rollback_baseline_requires_matching_approved_build(
    bundle, capsys, tmp_path, monkeypatch, field, value
):
    change = bundle("assistant")
    path = tmp_path / "baseline.json"
    base = json.loads(path.read_text())
    base[field] = value
    change["baseline_sha256"] = record(path, base)
    monkeypatch.setenv("ROLLOUT_BASELINE_SHA256", change["baseline_sha256"])
    monkeypatch.setenv("ROLLOUT_CHANGE_SHA256", record(tmp_path / "change.json", change))
    run(capsys, valid=False)


def test_refuse_approved_sql_for_another_reporting_target(bundle, capsys, tmp_path, monkeypatch):
    change = bundle("reporting")
    path = tmp_path / "baseline.json"
    base = json.loads(path.read_text())
    sql = tmp_path / "prior.sql"
    sql.write_text(sql.read_text().replace("analytics.trends", "analytics.other"))
    base["ddl_sha256"] = digest(sql)
    change["baseline_sha256"] = record(path, base)
    monkeypatch.setenv("ROLLOUT_BASELINE_SHA256", change["baseline_sha256"])
    monkeypatch.setenv("ROLLOUT_CHANGE_SHA256", record(tmp_path / "change.json", change))
    run(capsys, valid=False)


def rebind_load(tmp_path, change, load):
    change["load_sha256"] = record(tmp_path / "load.json", load)
    cleanup = tmp_path / "cleanup.json"
    receipt = json.loads(cleanup.read_bytes())
    receipt["load_sha256"] = change["load_sha256"]
    change["load_cleanup_sha256"] = record(cleanup, receipt)


@pytest.mark.parametrize("setting,limit", [
    ("P95_LIMIT_SECONDS", "2"), ("P99_LIMIT_SECONDS", "8"),
    ("MAX_ERROR_RATE_PERCENT", "0"), ("QUERY_TIMEOUT_SECONDS", "30"),
    ("MAX_BYTES_BILLED", "1048576"), ("P95_LIMIT_SECONDS", "nan"),
])
def test_stage_respects_tighter_approved_limits(bundle, capsys, monkeypatch, setting, limit):
    bundle(percent=5)
    run(capsys, valid=True)
    monkeypatch.setenv("LOAD_TEST_" + setting, limit)
    run(capsys, valid=False)


@pytest.mark.parametrize("source", ["probe", "restore", "load", "cleanup"])
def test_new_evidence_needs_new_approval(bundle, capsys, tmp_path, monkeypatch, source):
    change = bundle(percent=5)
    reviewed = datetime.fromisoformat(change["generated_at"])
    later = reviewed + timedelta(minutes=1)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return later.astimezone(tz)

    monkeypatch.setattr(rollout, "datetime", Clock)
    path = tmp_path / (source + ".json")
    data = json.loads(path.read_bytes())
    data["generated_at"] = later.isoformat()
    if source == "load":
        rebind_load(tmp_path, change, data)
        # Preserve load -> cleanup ordering to isolate the approval boundary.
        path = tmp_path / "cleanup.json"
        data = json.loads(path.read_bytes())
        data["generated_at"] = later.isoformat()
    key = "load_cleanup" if source in ("load", "cleanup") else source
    change[key + "_sha256"] = record(path, data)
    monkeypatch.setenv("ROLLOUT_CHANGE_SHA256", record(tmp_path / "change.json", change))
    run(capsys, valid=False)
    change["generated_at"] = later.isoformat()
    monkeypatch.setenv("ROLLOUT_CHANGE_SHA256", record(tmp_path / "change.json", change))
    run(capsys, valid=True)


@pytest.mark.parametrize("field,value", [
    ("range_days", 89), ("range_days", 90.0), ("query_timeout_seconds", 301),
    ("maximum_bytes_billed", 10_737_418_241), ("query_timeout_seconds", True),
    ("concurrency", 5.0), ("samples", 101.0), ("max_error_rate_percent", True),
    ("p99_limit_seconds", "10"),
])
def test_stage_checks_measured_range_and_limits(
    bundle, capsys, tmp_path, monkeypatch, field, value
):
    change = bundle(percent=5)
    path = tmp_path / "load.json"
    data = json.loads(path.read_text())
    data["contract"][field] = value
    rebind_load(tmp_path, change, data)
    monkeypatch.setenv("ROLLOUT_CHANGE_SHA256", record(tmp_path / "change.json", change))
    run(capsys, valid=False)


def test_trusted_policy_cannot_be_relaxed_by_relabeling_load_results(
    bundle, capsys, tmp_path, monkeypatch
):
    change = bundle(percent=5)
    path = tmp_path / "load.json"
    data = json.loads(path.read_text())
    data.update(p95_seconds=6, p99_seconds=11)
    data["contract"].update(p95_limit_seconds=6, p99_limit_seconds=11)
    rebind_load(tmp_path, change, data)
    monkeypatch.setenv("ROLLOUT_CHANGE_SHA256", record(tmp_path / "change.json", change))
    run(capsys, valid=False)


@pytest.mark.parametrize(
    "source,field,value",
    [
        ("cleanup", "remaining", {}), ("cleanup", "removed", {}), ("cleanup", "open_jobs", 1),
        ("cleanup", "inventory_sha256", "c" * 64), ("cleanup", "temporary_paths_remaining", False),
        ("cleanup", "generated_at", "2000-01-01T00:00:00Z"),
        ("cleanup", "run", "77777777-7777-4777-8777-777777777777"),
        ("change", "percent", 25), ("change", "release_sha", BASE),
        ("change", "schema_version", True), ("change", "compatible", 1),
        ("change", "percent", 100.0), ("window", "critical_incidents", False),
        ("window", "p99_ms", "5000"), ("window", "requests", 100.0),
        ("load", "peak_concurrency", 5.0), ("probe", "unknown", "private-extra"),
        ("restore", "unknown", "private-extra"),
        ("change", "run_id", True), ("change", "repository", "attacker/fork"),
        ("change", "event", "push"), ("change", "conclusion", "failure"),
        ("change", "build_action", "deploy"),
        ("change", "workflow", "other.yml"), ("change", "revision", "other-00001"),
        ("change", "image", image("assistant", 2)), ("change", "windows", []),
        ("change", "traffic", {"assistant-00000": 100, REVISION: 0}),
        ("change", "release_manifest_sha256", "b" * 64),
        ("change", "generated_at", (NOW - timedelta(hours=2)).isoformat()),
        ("window", "requests", 0), ("window", "critical_incidents", 1),
        ("window", "percent", 25), ("window", "errors", 1), ("window", "p99_ms", 5001),
        ("window", "p95_ms", float("nan")), ("window", "started_at", NOW.isoformat()),
        ("load", "dataset", "wrong"), ("load", "procedure", "wrong"),
        ("load", "release_sha", BASE), ("load", "reporting_timezone", "UTC"),
        ("load", "samples_attempted", 0), ("load", "samples_succeeded", 0),
        ("load", "fixture_size_verified", 1), ("load", "fixture_events_observed", 999999),
        ("load", "samples_failed", False), ("load", "error_rate_percent", 0),
        ("load", "elapsed_seconds", 29), ("load", "peak_concurrency", 4),
        ("load", "start_date", "2001-01-01"), ("load", "mean_seconds", 3.0),
        ("load", "p95_seconds", 5.1), ("load", "p99_seconds", float("inf")),
        ("load", "status", "fail"), ("load", "violations", ["error_rate"]),
        ("load", "generated_at", (NOW + timedelta(days=1)).isoformat()),
        ("probe", "checks", []), ("restore", "recovery_verified", False),
        ("restore", "generated_at", (NOW - timedelta(days=31)).isoformat()),
        ("restore", "restore_cluster", "wrong-dr-restore"),
    ],
)
def test_stage_revalidates_approved_values(
    bundle, capsys, tmp_path, monkeypatch, source, field, value
):
    change = bundle(percent=100)
    if source == "change":
        change[field] = value
    elif source == "cleanup":
        path = tmp_path / "cleanup.json"
        receipt = json.loads(path.read_bytes())
        receipt[field] = value
        change["load_cleanup_sha256"] = record(path, receipt)
    elif source == "window":
        change["windows"][0][field] = value
    else:
        path = tmp_path / (source + ".json")
        data = json.loads(path.read_text())
        data[field] = value
        if source == "load":
            rebind_load(tmp_path, change, data)
        else:
            change[source + "_sha256"] = record(path, data)
    monkeypatch.setenv("ROLLOUT_CHANGE_SHA256", record(tmp_path / "change.json", change))
    run(capsys, valid=False)


@pytest.mark.parametrize("source", ["baseline", "change", "window", "load", "contract"])
@pytest.mark.parametrize("edit", ["remove", "add"])
def test_strict_stage_records_even_after_reapproval(
    bundle, capsys, tmp_path, monkeypatch, source, edit
):
    change = bundle(percent=25)
    baseline = json.loads((tmp_path / "baseline.json").read_text())
    load = json.loads((tmp_path / "load.json").read_text())
    record_to_edit, required = {
        "baseline": (baseline, "workflow"),
        "change": (change, "compatible"),
        "window": (change["windows"][0], "errors"),
        "load": (load, "fixture_size_verified"),
        "contract": (load["contract"], "query_timeout_seconds"),
    }[source]
    if edit == "remove":
        del record_to_edit[required]
    else:
        record_to_edit["unsupported_approval"] = "private-extra"
    rebind_load(tmp_path, change, load)
    change["baseline_sha256"] = record(tmp_path / "baseline.json", baseline)
    monkeypatch.setenv("ROLLOUT_BASELINE_SHA256", change["baseline_sha256"])
    monkeypatch.setenv("ROLLOUT_CHANGE_SHA256", record(tmp_path / "change.json", change))
    run(capsys, valid=False)


@pytest.mark.parametrize("component", TARGETS)
def test_rollback_refuses_stage_only_fields(bundle, capsys, tmp_path, monkeypatch, component):
    change = bundle(component)
    change["percent"] = 100
    monkeypatch.setenv("ROLLOUT_CHANGE_SHA256", record(tmp_path / "change.json", change))
    run(capsys, valid=False)


def test_reject_duplicate_json_keys_and_never_echo_arguments(bundle, tmp_path, monkeypatch, capsys):
    bundle(percent=5)
    path = tmp_path / "change.json"
    path.write_text('{"percent":5,' + path.read_text()[1:])
    monkeypatch.setenv("ROLLOUT_CHANGE_SHA256", digest(path))
    run(capsys, valid=False)
    monkeypatch.setattr(sys, "argv", ["rollout", "--private"])
    run(capsys, valid=False)


@pytest.mark.parametrize("name,value", [
    ("LOAD_TEST_FIXTURE_EVENTS", "10000000"), ("LOAD_TEST_RANGE_DAYS", "30"),
    ("LOAD_TEST_TENANT_ID", "66666666-6666-4666-8666-666666666666"),
    ("LOAD_TEST_SUBJECT_ID", "66666666-6666-4666-8666-666666666666"),
    ("DEFAULT_TENANT_ID", "33333333-3333-4333-8333-333333333333"),
    ("DEMO_SUBJECT_ID", "44444444-4444-4444-8444-444444444444"),
    ("LOAD_INVENTORY_SHA256", "d" * 64),
])
def test_stage_rechecks_independent_fixture_and_owner(bundle, capsys, monkeypatch, name, value):
    bundle(percent=5)
    monkeypatch.setenv(name, value)
    run(capsys, valid=False)


@pytest.mark.parametrize("file", ["seed.json", "cleanup.json"])
def test_stage_rechecks_private_manifests(bundle, capsys, tmp_path, file):
    bundle(percent=5)
    path = tmp_path / file
    path.write_bytes(path.read_bytes() + b" ")
    run(capsys, valid=False)
