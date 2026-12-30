import platform
import shutil
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from migration_fixtures import UPGRADE_BASELINES, FakeCursor

from setup import check_python, ci_pytest, verify_environment
from setup.migration_runner import (
    REVIEWED_COUNT,
    apply_migrations,
    discover_migrations,
    migration_manifest_sha256,
    plan_migrations,
)


def test_ci_requires_the_release_interpreter_and_full_checks():
    workflows = Path(".github/workflows")
    jobs = yaml.safe_load((workflows / "ci.yml").read_text(encoding="utf-8"))["jobs"]
    ci = jobs["test"]
    assert ci["name"] == "test"
    assert "strategy" not in ci and "if" not in ci
    assert not ci.get("continue-on-error")
    steps = ci["steps"]
    assert all("if" not in step and not step.get("continue-on-error") for step in steps)
    setup, = [s for s in steps if s.get("uses", "").startswith("actions/setup-python@")]
    assert setup["with"]["python-version"] == check_python.BASELINE
    commands = [step.get("run", "") for step in steps]
    check = "python -I -B setup/check_python.py"
    assert commands.index(check) < commands.index("python -m pip install -r requirements-dev.txt")
    assert "python -m pip check" in commands
    assert "python -m setup.verify_environment" in commands
    assert "ruff check ." in commands
    assert "mypy main.py pacetrellis setup" in commands
    assert "python setup/evaluate_contracts.py" in commands
    assert "pip-audit --strict -r requirements-dev.txt" in commands
    assert "python -m setup.image_contract" in commands
    secret_scan, = [s for s in steps if s.get("name") == "Secret scan"]
    assert "gitleaks" in secret_scan["run"]
    assert "scan git --log-opts=\"--all HEAD\"" in secret_scan["run"]
    assert "scan dir" in secret_scan["run"]
    frontend_step, = [s for s in steps if s.get("working-directory") == "frontend"]
    for item in (
        "npm ci", "npm run lint", "npm run typecheck", "npm test",
        "npm audit --omit=dev --audit-level=high", "npm run build",
        "git diff --exit-code -- ../pacetrellis/console",
    ):
        assert item in frontend_step["run"]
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
    assert upload["with"]["path"] == "offline-release-evidence.json"
    syntax, = [s for s in steps if "shellcheck" in s.get("run", "")]
    assert 'for script in setup/*.sh cleanup/*.sh; do bash -n "$script"' in syntax["run"]
    assert "shellcheck -x setup/*.sh cleanup/*.sh" in syntax["run"]
    assert "node --check pacetrellis/console/console.js" in syntax["run"]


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
        for stage in ("setup", "call", "teardown"):
            if case == "missing_report" and stage == "call":
                continue
            report = SimpleNamespace(
                nodeid=item.nodeid, when=stage, passed=case != "skipped" or stage != "setup"
            )
            suite.pytest_runtest_logreport(report)
            if case == "duplicate_report" and stage == "call":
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
    path = Path(".github/workflows/cloud-validation.yml")
    jobs = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]
    steps = jobs["approved-cloud-change"]["steps"]
    setup, = [s for s in steps if s.get("uses", "").startswith("actions/setup-python@")]
    assert setup["with"]["python-version"] == check_python.BASELINE
    commands = [s.get("run") for s in steps if not s.get("if")]
    assert commands.index("python -I -B setup/check_python.py") < commands.index(
        "python -m pip install -r requirements-setup.txt"
    )


def test_offline_contract_records_runtime_and_role():
    from setup.offline_release_checks import build_evidence

    payload = build_evidence(Path("."))
    assert {"setup/load_test.py", "setup/staging_probe.py"} <= payload["artifact_sha256"].keys()
    assert payload["python_version"] == platform.python_version()
    assert payload["python_role"] == check_python.check_runtime()


def test_replay_requires_exact_pacetrellis_checksums():
    migrations = discover_migrations(Path("setup"))
    installed = {item.version: item.checksum for item in migrations}
    assert apply_migrations(FakeCursor(installed), migrations) == []
    # The earlier SQL cannot be mixed with the current lineage, even for one row.
    previous = {
        0: "597695114fae379bc6b7f77054cd36e3cf9d1bf93fad0da1d7289a3a8f6ff132",
        3: "49f89aafd48188bc7503e9db2d2f9bd769d99d4c344c76ba49c8884ce18c2e47",
    }
    for index, old_checksum in previous.items():
        current = migrations[index]
        with pytest.raises(RuntimeError, match="changed after application"):
            plan_migrations(FakeCursor({**installed, current.version: old_checksum}), migrations)
        corrupt = {**installed, current.version: "0" * 64}
        with pytest.raises(RuntimeError, match="changed after application"):
            plan_migrations(FakeCursor(corrupt), migrations)
        changed = list(migrations)
        changed[index] = replace(current, checksum="1" * 64)
        with pytest.raises(RuntimeError, match="changed after application"):
            plan_migrations(FakeCursor(installed), changed)


def test_migration_prefixes_match_reviewed_manifests():
    migrations = discover_migrations(Path("setup"))
    for count, digest in UPGRADE_BASELINES:
        assert migration_manifest_sha256(migrations[:count]) == digest


@pytest.fixture
def released_setup(tmp_path):
    # Keep synthetic suffix tests independent of any later real migrations.
    (tmp_path / "migrations").mkdir()
    for item in discover_migrations(Path("setup"))[:REVIEWED_COUNT]:
        shutil.copyfile(item.path, tmp_path / item.path.relative_to("setup"))
    return tmp_path


@pytest.mark.parametrize("version", [38, 39, 40, 41])
@pytest.mark.parametrize("change", ["edit", "truncate"])
def test_fresh_install_rejects_damaged_release_templates(released_setup, version, change):
    templates = discover_migrations(released_setup)
    if change == "edit":
        templates[version - 1].path.write_text("SELECT 1;", encoding="utf-8")
    else:
        for item in templates[version - 1:]:
            item.path.unlink()
    with pytest.raises(ValueError, match=f"history through {REVIEWED_COUNT:04d}"):
        discover_migrations(released_setup)


def test_only_a_consecutive_suffix_can_follow_the_release(released_setup):
    folder = released_setup / "migrations"
    first = f"{REVIEWED_COUNT + 1:04d}_first"
    second = f"{REVIEWED_COUNT + 2:04d}_second"
    (folder / f"{second}.sql").write_text("SELECT 2;", encoding="utf-8")
    with pytest.raises(ValueError, match=f"expected migration {REVIEWED_COUNT + 1:04d}"):
        discover_migrations(released_setup)
    (folder / f"{first}.sql").write_text("SELECT 1;", encoding="utf-8")
    migrations = discover_migrations(released_setup)
    cursor = FakeCursor({item.version: item.checksum for item in migrations[:REVIEWED_COUNT]})
    plan = plan_migrations(cursor, migrations)
    assert plan.pending == (first, second)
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
