"""Check the selected CPython lane before installing or importing any dependencies."""

import argparse
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
with (ROOT / "pyproject.toml").open("rb") as config:
    POLICY = tomllib.load(config)["tool"]["release"]
BASELINE: str = POLICY["python"]
COMPATIBILITY: list[str] = POLICY["compatibility"]


def check_runtime(expected: str) -> str:
    if expected not in (BASELINE, *COMPATIBILITY):
        raise ValueError(f"Unsupported Python target {expected}")
    version = sys.version_info
    actual = f"{version.major}.{version.minor}"
    if (
        sys.implementation.name != "cpython"
        or version.releaselevel != "final"
        or actual != expected
    ):
        raise ValueError(
            f"Expected stable CPython {expected}. Found {sys.implementation.name} "
            f"{sys.version.split()[0]} at {sys.executable}"
        )
    return "release baseline" if expected == BASELINE else "compatibility only"


def check_arguments() -> str:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected", default=BASELINE, choices=[BASELINE, *COMPATIBILITY])
    try:
        role = check_runtime(parser.parse_args().expected)
        return f"CPython {sys.version.split()[0]} ({role})"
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
