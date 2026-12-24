import platform
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from migration_fixtures import MERGED_BASELINES, FakeCursor

from setup import check_python, ci_pytest, verify_environment
from setup.migration_runner import (
    apply_migrations,
    discover_migrations,
    migration_manifest_sha256,
    plan_migrations,
)


def test_ci_requires_every_python_lane_and_only_publishes_baseline_evidence():
    workflows = Path(".github/workflows")
    jobs = yaml.safe_load((workflows / "ci.yml").read_text(encoding="utf-8"))["jobs"]
    ci = jobs["test"]
    gate = jobs["all-python-versions"]
    assert gate["name"] == gate["needs"] == "test"
    assert gate["if"] == "always()"
    assert gate["steps"] == [{"run": 'test "${{ needs.test.result }}" = "success"'}]
    baseline = check_python.BASELINE
    assert ci["strategy"]["matrix"]["python-version"] == [baseline, *check_python.COMPATIBILITY]
    assert ci["strategy"]["fail-fast"] is False
    assert not ci.get("continue-on-error")
    steps = ci["steps"]
    selected = "${{ matrix.python-version }}"
    setup, = [s for s in steps if s.get("uses", "").startswith("actions/setup-python@")]
    assert setup["with"]["python-version"] == selected
    commands = [
        s.get("run", "") for s in steps if not s.get("if") and not s.get("continue-on-error")
    ]
    check = f'python -I -B setup/check_python.py --expected "{selected}"'
    assert commands.index(check) < commands.index("python -m pip install -r requirements-dev.txt")
    assert "python -m pip check" in commands
    assert f'python -m setup.verify_environment --expected "{selected}"' in commands
    regression, = [s for s in steps if "python -m pytest" in s.get("run", "")]
    run = regression["run"]
    assert run in commands and regression["shell"] == "bash"
    assert regression["env"]["POSTGRES_ID"] == "${{ job.services.postgres.id }}"
    assert ci["services"]["postgres"]["ports"] == ["127.0.0.1:5432:5432"]
    checks = [
        '[[ -f "$TEST_CHROMIUM" && -x "$TEST_CHROMIUM" ]]',
        'docker port "$POSTGRES_ID" 5432/tcp',
        'scratch="$(mktemp -d "${RUNNER_TEMP:?}/pytest.XXXXXXXX")"',
        """trap 'rm -rf -- "$scratch"' EXIT""",
        'python -m pytest -ra --basetemp "$scratch/tests" -p setup.ci_pytest',
    ]
    assert [run.index(check) for check in checks] == sorted(run.index(check) for check in checks)
    upload, = [s for s in steps if s.get("uses", "").startswith("actions/upload-artifact@")]
    assert upload["if"] == f"matrix.python-version == '{baseline}'"
    syntax, = [s for s in steps if "shellcheck" in s.get("run", "")]
    assert syntax["if"] == upload["if"]
    assert 'for script in setup/*.sh cleanup/*.sh; do bash -n "$script"' in syntax["run"]
    assert "shellcheck -x setup/*.sh cleanup/*.sh" in syntax["run"]
    assert "node --check productivity_intelligence/console/console.js" in syntax["run"]


@pytest.mark.parametrize("case", [
    "complete", "empty", "no_browser", "no_sql", "collection_skip", "deselected",
    "skipped", "missing_report", "duplicate_report", "failed",
])
def test_ci_requires_complete_successful_reports(tmp_path, case):
    suite = ci_pytest.RequiredSuite()
    session = SimpleNamespace(
        items=[], config=SimpleNamespace(rootpath=tmp_path), exitstatus=pytest.ExitCode.OK
    )
    for name, missing in (("console_browser", "no_browser"), ("release_postgres", "no_sql")):
        if case in ("empty", missing):
            continue
        path = tmp_path / "tests" / f"test_{name}.py"
        item = SimpleNamespace(path=path, nodeid=f"{name}::test_example")
        session.items.append(item)
        for phase in ("setup", "call", "teardown"):
            if case == "missing_report" and phase == "call":
                continue
            report = SimpleNamespace(
                nodeid=item.nodeid, when=phase, passed=case != "skipped" or phase != "setup"
            )
            suite.pytest_runtest_logreport(report)
            if case == "duplicate_report" and phase == "call":
                suite.pytest_runtest_logreport(report)
    if case == "failed":
        session.exitstatus = pytest.ExitCode.INTERRUPTED
    suite.pytest_collectreport(SimpleNamespace(passed=case != "collection_skip"))
    suite.pytest_deselected(session.items if case == "deselected" else [])
    suite.pytest_sessionfinish(session, session.exitstatus)
    assert session.exitstatus == {
        "complete": pytest.ExitCode.OK,
        "failed": pytest.ExitCode.INTERRUPTED,
    }.get(case, pytest.ExitCode.TESTS_FAILED)


def test_ci_counts_parent_call_once_and_still_rejects_skipped_subtests(monkeypatch):
    class Subtest(SimpleNamespace):
        pass

    suite = ci_pytest.RequiredSuite()
    with monkeypatch.context() as patch:
        patch.setattr(pytest, "SubtestReport", Subtest, raising=False)
        suite.pytest_runtest_logreport(Subtest(nodeid="parent", when="call", passed=True))
        assert not suite.passed and not suite.incomplete
        suite.pytest_runtest_logreport(Subtest(nodeid="parent", when="call", passed=False))
        assert suite.incomplete


def test_protected_workflow_checks_baseline_before_installation():
    path = Path(".github/workflows/phase5-cloud-validation.yml")
    jobs = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]
    steps = jobs["approved-cloud-change"]["steps"]
    setup, = [s for s in steps if s.get("uses", "").startswith("actions/setup-python@")]
    assert setup["with"]["python-version"] == check_python.BASELINE
    commands = [s.get("run") for s in steps if not s.get("if")]
    assert commands.index("python -I -B setup/check_python.py") < commands.index(
        "python -m pip install -r requirements-setup.txt"
    )


def test_offline_contract_records_runtime_and_role():
    from setup.phase3_validate import build_evidence

    payload = build_evidence(Path("."))
    assert {"setup/load_test.py", "setup/staging_probe.py"} <= payload["artifact_sha256"].keys()
    minor = platform.python_version().rsplit(".", 1)[0]
    assert payload["python_version"] == platform.python_version()
    assert payload["python_role"] == check_python.check_runtime(minor)


def test_merged_runtime_history_is_immutable():
    migrations = discover_migrations(Path("setup"))
    for count, digest in MERGED_BASELINES:
        assert migration_manifest_sha256(migrations[:count]) == digest


@pytest.fixture
def released_setup(tmp_path):
    # Keep synthetic suffix tests independent of any later real migrations.
    (tmp_path / "migrations").mkdir()
    for item in discover_migrations(Path("setup"))[:38]:
        shutil.copyfile(item.path, tmp_path / item.path.relative_to("setup"))
    return tmp_path


@pytest.mark.parametrize("change", ["edit", "remove"])
def test_fresh_install_rejects_damaged_release_templates(released_setup, change):
    last = released_setup / "migrations/0038_session_summaries.sql"
    if change == "edit":
        last.write_text("SELECT 1;", encoding="utf-8")
    else:
        last.unlink()
    with pytest.raises(ValueError, match="history through 0038"):
        discover_migrations(released_setup)


def test_only_a_consecutive_suffix_can_follow_the_release(released_setup):
    folder = released_setup / "migrations"
    (folder / "0040_second.sql").write_text("SELECT 2;", encoding="utf-8")
    with pytest.raises(ValueError, match="expected migration 0039"):
        discover_migrations(released_setup)
    (folder / "0039_first.sql").write_text("SELECT 1;", encoding="utf-8")
    migrations = discover_migrations(released_setup)
    cursor = FakeCursor({item.version: item.checksum for item in migrations[:38]})
    plan = plan_migrations(cursor, migrations)
    assert plan.pending == ("0039_first", "0040_second")
    assert plan.manifest_sha256 == migration_manifest_sha256(migrations)
    assert apply_migrations(cursor, migrations) == list(plan.pending)
    assert apply_migrations(cursor, migrations) == []


@pytest.mark.parametrize("name", ["0002_duplicate.sql", "0004_gap.sql", "bad.sql", "0003_.sql"])
def test_migration_inventory_refuses_unordered_or_unrecognized_sql(tmp_path, name):
    (tmp_path / "alloydb_schema.sql").touch()
    folder = tmp_path / "migrations"
    folder.mkdir()
    (folder / "0002_first.sql").touch()
    (folder / name).touch()
    with pytest.raises(ValueError, match="expected migration"):
        discover_migrations(tmp_path)


@pytest.mark.parametrize("error", ["gap", "changed after application", "newer than this image"])
def test_invalid_database_history_stops_before_applying_sql(error):
    migrations = discover_migrations(Path("setup"))
    history = {item.version: item.checksum for item in migrations[:38]}
    if error == "gap":
        del history["0037_calendar_review"]
    elif error == "changed after application":
        history["0038_session_summaries"] = "0" * 64
    else:
        history["9999_unexpected"] = "0" * 64
    cursor = FakeCursor(history)
    with pytest.raises(RuntimeError, match=error):
        apply_migrations(cursor, migrations)
    assert "BEGIN" not in cursor.operations


def test_offline_pin_check_includes_nested_requirements_and_missing_extras(tmp_path, monkeypatch):
    (tmp_path / "requirements-dev.txt").write_text("-r runtime.txt\n# tooling\ntool==2\n")
    (tmp_path / "runtime.txt").write_text("sdk[extra]==1.2\nother==1\n")

    def installed(name):
        if name == "other":
            raise verify_environment.metadata.PackageNotFoundError(name)
        return {"tool": "2", "sdk": "1.1"}[name]

    monkeypatch.setattr(verify_environment.metadata, "version", installed)
    assert verify_environment.verify(tmp_path) == [
        "runtime.txt: expected sdk[extra]==1.2, found 1.1",
        "runtime.txt: expected other==1, found missing",
    ]
