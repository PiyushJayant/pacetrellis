"""Require stable CPython 3.15 before installing dependencies or importing the app."""

import argparse
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
with (ROOT / "pyproject.toml").open("rb") as config:
    BASELINE: str = tomllib.load(config)["tool"]["release"]["python"]


def check_runtime() -> str:
    version = sys.version_info
    if (
        sys.implementation.name != "cpython"
        or version.releaselevel != "final"
        or f"{version.major}.{version.minor}" != BASELINE
    ):
        raise ValueError(
            f"Expected stable CPython {BASELINE}. Found {sys.implementation.name} "
            f"{sys.version.split()[0]} at {sys.executable}"
        )
    return "release baseline"


def check_arguments() -> str:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        return f"CPython {sys.version.split()[0]} ({check_runtime()})"
    except ValueError as exc:
        parser.error(str(exc))


def check_sources(root: Path) -> int:
    sources = [root / "main.py"]
    for name in ("productivity_intelligence", "setup", "tests"):
        sources.extend(sorted((root / name).rglob("*.py")))
    for path in sources:
        compile(path.read_bytes(), str(path.relative_to(root)), "exec", dont_inherit=True)
    return len(sources)


if __name__ == "__main__":
    print(check_arguments())
    print(f"Compiled {check_sources(ROOT)} Python files without importing them.")
