"""Run using stdlib unittest even when the offline wheel cache is incomplete."""

import json
import runpy
import sys
import tomllib
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from setup import check_python as runtime


class PythonBaselineTests(unittest.TestCase):
    def test_offline_load_plan_and_receipt_checks_need_no_provider_sdks(self):
        args = [
            "load_test", "--project", "offline-validation", "--dataset", "reports",
            "--procedure", "aggregate", "--region", "us-central1", "--evidence", "",
        ]
        output = StringIO()
        with (
            patch.dict(sys.modules, {"google.cloud": None, "toolbox_core": None}),
            patch.object(sys, "path", sys.path.copy()),
        ):
            with patch.object(sys, "argv", args), redirect_stdout(output):
                runpy.run_path(str(runtime.ROOT / "setup/load_test.py"), run_name="__main__")
            smoke = runpy.run_path(str(runtime.ROOT / "setup/smoke_test.py"))
            self.assertEqual(smoke["decode_rows"]('[{"id": 1}]'), [{"id": 1}])
        self.assertEqual(json.loads(output.getvalue())["mode"], "plan")

    def test_build_and_type_targets(self):
        self.assertEqual(runtime.BASELINE, "3.15")
        with (runtime.ROOT / "pyproject.toml").open("rb") as config:
            tools = tomllib.load(config)["tool"]
        self.assertEqual(tools["mypy"]["python_version"], runtime.BASELINE)
        self.assertEqual(tools["release"], {"python": runtime.BASELINE})
        for name in ("Dockerfile", "Dockerfile.migrate"):
            source = (runtime.ROOT / name).read_text(encoding="utf-8")
            self.assertEqual(source.splitlines()[0], f"FROM python:{runtime.BASELINE}-slim")

    def test_interpreter_matches_the_release(self):
        self.assertEqual(runtime.check_runtime(), "release baseline")
        self.assertEqual(f"{sys.version_info.major}.{sys.version_info.minor}", runtime.BASELINE)

    def test_command_cannot_override_the_required_version(self):
        with patch.object(sys, "argv", ["check_python.py", "--expected", "0.0"]):
            with self.assertRaises(SystemExit) as error:
                runtime.check_arguments()
            self.assertEqual(error.exception.code, 2)

    def test_wrong_minor_and_prerelease_are_rejected(self):
        for version in (
            SimpleNamespace(major=3, minor=0, releaselevel="final"),
            SimpleNamespace(major=3, minor=15, releaselevel="candidate"),
        ):
            with self.subTest(version=version), patch.object(sys, "version_info", version):
                with self.assertRaisesRegex(ValueError, "Expected stable CPython"):
                    runtime.check_runtime()

    def test_compile_includes_nested_sources_without_executing_them(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "main.py").write_text("raise RuntimeError")
            for name in ("setup", "productivity_intelligence", "tests"):
                nested = root / name / "nested"
                nested.mkdir(parents=True)
                (nested / "module.py").write_text("raise RuntimeError")
            self.assertEqual(runtime.check_sources(root), 4)
            (root / "tests" / "invalid.py").write_text("if :")
            with self.assertRaises(SyntaxError):
                runtime.check_sources(root)
