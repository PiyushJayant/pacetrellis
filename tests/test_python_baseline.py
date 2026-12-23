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
        self.assertEqual(runtime.COMPATIBILITY, ["3.14", "3.13", "3.12", "3.11"])
        with (runtime.ROOT / "pyproject.toml").open("rb") as config:
            tools = tomllib.load(config)["tool"]
        self.assertEqual(tools["mypy"]["python_version"], runtime.BASELINE)
        floor = runtime.COMPATIBILITY[-1].replace(".", "")
        self.assertEqual(tools["ruff"]["target-version"], f"py{floor}")
        for name in ("Dockerfile", "Dockerfile.migrate"):
            source = (runtime.ROOT / name).read_text(encoding="utf-8")
            self.assertEqual(source.splitlines()[0], f"FROM python:{runtime.BASELINE}-slim")

    def test_actual_interpreter_must_match_selected_lane(self):
        actual = f"{sys.version_info.major}.{sys.version_info.minor}"
        for target in (runtime.BASELINE, *runtime.COMPATIBILITY):
            with self.subTest(target=target):
                if actual == target:
                    role = (
                        "release baseline" if target == runtime.BASELINE else "compatibility only"
                    )
                    self.assertEqual(role, runtime.check_runtime(target))
                else:
                    with self.assertRaisesRegex(ValueError, "Expected stable CPython"):
                        runtime.check_runtime(target)

    def test_default_requires_baseline_even_when_alias_points_elsewhere(self):
        with patch.object(sys, "argv", ["check_python.py"]), patch.object(
            runtime, "check_runtime", return_value="checked"
        ) as check:
            self.assertIn("(checked)", runtime.check_arguments())
            check.assert_called_once_with(runtime.BASELINE)

    def test_unlisted_or_prerelease_interpreter_cannot_qualify(self):
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            runtime.check_runtime("3.16")
        candidate = SimpleNamespace(major=3, minor=15, releaselevel="candidate")
        with patch.object(sys, "version_info", candidate):
            with self.assertRaisesRegex(ValueError, "Expected stable CPython"):
                runtime.check_runtime(runtime.BASELINE)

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
