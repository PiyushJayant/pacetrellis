"""Check the local interpreter against direct development pins without network access."""

from importlib import metadata
from pathlib import Path

from packaging.requirements import Requirement

from setup.check_python import check_arguments


def verify(root: Path) -> list[str]:
    errors = []
    pending = [root / "requirements-dev.txt"]
    checked: set[Path] = set()
    while pending:
        path = pending.pop()
        if path in checked:
            continue
        checked.add(path)
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.partition("#")[0].strip()
            if not line:
                continue
            if line.startswith("-r "):
                pending.append(path.parent / line[3:].strip())
                continue
            requirement = Requirement(line)
            if requirement.marker and not requirement.marker.evaluate():
                continue
            try:
                installed = metadata.version(requirement.name)
            except metadata.PackageNotFoundError:
                installed = "missing"
            if installed == "missing" or not requirement.specifier.contains(installed):
                errors.append(f"{path.name}: expected {requirement}, found {installed}")
    return errors


if __name__ == "__main__":
    print(check_arguments())
    problems = verify(Path(__file__).resolve().parent.parent)
    if problems:
        raise SystemExit("\n".join(problems))
    print("Installed development packages match the direct requirements.")
