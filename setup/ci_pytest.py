"""Require complete regression results when CI selects this plugin explicitly."""

import sys
from collections import Counter

import pytest


class RequiredSuite:
    def __init__(self) -> None:
        self.passed: Counter[tuple[str, str]] = Counter()
        self.incomplete = False

    def pytest_collectreport(self, report):
        if not report.passed:
            self.incomplete = True

    def pytest_deselected(self, items):
        if items:
            self.incomplete = True

    def pytest_runtest_logreport(self, report):
        if not report.passed:
            self.incomplete = True
        # Pytest 9 emits extra call reports for unittest.subTest under the parent's node ID.
        elif not isinstance(report, getattr(pytest, "SubtestReport", ())):
            self.passed[report.nodeid, report.when] += 1

    def pytest_sessionfinish(self, session, exitstatus):
        if exitstatus != pytest.ExitCode.OK:
            return
        tests = session.config.rootpath / "tests"
        required = {tests / "test_console_browser.py", tests / "test_release_postgres.py"}
        required.update(tests.rglob("test_*.py"))
        files = {item.path for item in session.items}
        expected = Counter(
            (item.nodeid, stage)
            for item in session.items
            for stage in ("setup", "call", "teardown")
        )
        missing = sorted(path.name for path in required - files)
        if self.incomplete or missing or self.passed != expected:
            print(
                f"\nIncomplete CI suite. Missing modules {missing}, "
                f"skipped or deselected tests {self.incomplete}, "
                f"missing reports {(expected - self.passed).total()}, "
                f"unexpected reports {(self.passed - expected).total()}.",
                file=sys.stderr,
            )
            session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_configure(config):
    config.pluginmanager.register(RequiredSuite())
