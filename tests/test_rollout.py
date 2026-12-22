"""Synthetic evidence for a read-only release rehearsal. No live credentials or SDK."""

import hashlib
import json
import sys
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from test_runtime_release import REVISION, SHA, reports  # noqa: F401

from setup import load_test, rollout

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
        workflow=".github/workflows/phase5-cloud-validation.yml",
        repository="PiyushJayant/productivity-intelligence-platform", conclusion="success",
    )


@pytest.fixture
def bundle(monkeypatch, tmp_path, reports):  # noqa: F811
    monkeypatch.setenv("WORKER_SERVICE_NAME", "worker")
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
            load.update(
                start_date=(last_day - timedelta(days=89)).isoformat(),
                end_date=last_day.isoformat(),
                project="test", region="us-central1", dataset="analytics", procedure="trends",
                reporting_timezone="Asia/Kolkata", release_sha=SHA,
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
    assert plan["requires_phase5_approval"] is True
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
    change["load_sha256"] = record(path, data)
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
    change["load_sha256"] = record(path, data)
    monkeypatch.setenv("ROLLOUT_CHANGE_SHA256", record(tmp_path / "change.json", change))
    run(capsys, valid=False)


@pytest.mark.parametrize(
    "source,field,value",
    [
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
    elif source == "window":
        change["windows"][0][field] = value
    else:
        path = tmp_path / (source + ".json")
        data = json.loads(path.read_text())
        data[field] = value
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
    change["load_sha256"] = record(tmp_path / "load.json", load)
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
