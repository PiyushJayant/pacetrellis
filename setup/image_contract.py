"""Check local release images without pulling, running or extracting image files."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tarfile
import tempfile
from pathlib import Path, PurePosixPath
from typing import IO

from setup.migration_runner import discover_migrations

ROOT = Path(__file__).resolve().parents[1]
ASSISTANT = "productivity-intelligence:test"
MIGRATE = "productivity-migrate:test"
TOOLS = {
    "productivity-toolbox:test": "tools.yaml",
    "productivity-dispatch-toolbox:test": "dispatch.yaml",
}
IMAGES = (ASSISTANT, MIGRATE, *TOOLS)
# Override any remote Docker endpoint configured in the runner's environment.
DOCKER = (
    "docker", "--host",
    "npipe:////./pipe/docker_engine" if os.name == "nt" else "unix:///var/run/docker.sock",
)
SENSITIVE = re.compile(
    r"\.env(?:\..*)?|gha-creds-.*\.json|(?:application_default_)?credentials\.json|"
    r"service[-_]account.*\.json|id_(?:rsa|ed25519)|.*\.(?:p12|pfx|key)|"
    r"release-manifest\.txt|(?:runtime-probe|runtime-restore|staging-probe|"
    r"offline-release-evidence)\.json",
    re.IGNORECASE,
)


def payload(image: str, root: Path) -> dict[str, bytes]:
    """Enumerate release inputs independently of the build's COPY instructions."""
    if image in TOOLS:
        name = TOOLS[image]
        files = {name: root / "mcp_toolbox" / name}
    elif image == ASSISTANT:
        files = {
            f"agents/{path.relative_to(root).as_posix()}": path
            for path in (root / "productivity_intelligence").rglob("*")
            if path.suffix in {".py", ".css", ".html", ".js"} and path.is_file()
        }
        if "agents/productivity_intelligence/agent.py" not in files:
            raise ValueError("missing assistant source")
        files.update({name: root / name for name in ("main.py", "requirements.txt")})
    elif image == MIGRATE:
        sources = [
            "requirements-migrate.txt",
            "productivity_intelligence/__init__.py", "productivity_intelligence/tokenization.py",
            "productivity_intelligence/config_values.py",
            "productivity_intelligence/resource_names.py",
            "setup/__init__.py", "setup/migrate.py", "setup/job_guard.py", "setup/env_values.py",
            "setup/migration_runner.py", "setup/privacy_job.py", "setup/cdc_database.py",
            "setup/cdc_contract.py", "setup/lifecycle.py", "setup/seed_demo.sql",
        ]
        # Check the migration manifest and consecutive additions.
        sources.extend(
            item.path.relative_to(root).as_posix() for item in discover_migrations(root / "setup")
        )
        files = {name: root / name for name in sources}
    else:
        raise ValueError("unknown release image")
    if any(path.is_symlink() for path in files.values()):
        raise ValueError("unexpected source link")
    return {f"app/{name}": path.read_bytes() for name, path in files.items()}


def verify_files(image: str, stream: IO[bytes], expected: dict[str, bytes]) -> None:
    pending = expected.copy()
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        for member in archive:
            path = PurePosixPath(member.name)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError("invalid image path")
            if any(SENSITIVE.fullmatch(part) for part in path.parts):
                raise ValueError(f"{image} contains a forbidden credential or evidence path")
            if path.parts[:1] != ("app",):
                continue
            if member.isdir():
                if path.parent == PurePosixPath("app/agents") and (
                    image != ASSISTANT or path.name != "productivity_intelligence"
                ):
                    raise ValueError(f"{image} contains an unexpected agent directory")
                continue
            if not member.isfile():
                raise ValueError(f"{image} application tree contains a link or special file")
            data = pending.pop(path.as_posix(), None)
            if data is None or len(data) != member.size:
                raise ValueError(f"{image} contains an unexpected, duplicate or resized file")
            source = archive.extractfile(member)
            if source is None or source.read() != data:
                raise ValueError(f"{image} differs from its reviewed inputs")
    if pending:
        raise ValueError(f"{image} is missing {len(pending)} application files")


def verify_config(image: str, config: dict) -> None:
    if any(
        re.search(r"PASSWORD|SECRET|TOKEN|CREDENTIAL|API_KEY", item.partition("=")[0], re.I)
        for item in config.get("Env") or []
    ):
        raise ValueError(f"{image} contains a credential environment variable")
    if image in TOOLS:
        command = [f"--tools-file=/app/{TOOLS[image]}", "--address=0.0.0.0", "--port=5000"]
    elif image == ASSISTANT:
        command = ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-8080}"]
    else:
        command = ["-m", "setup.migrate"]
    if config.get("Cmd") != command:
        raise ValueError(f"{image} has an unexpected startup command")
    entrypoint = ["/toolbox"] if image in TOOLS else ["python"] if image == MIGRATE else []
    if (config.get("Entrypoint") or []) != entrypoint or config.get("WorkingDir") != "/app":
        raise ValueError(f"{image} has an unexpected entrypoint or working directory")
    if image in TOOLS and config.get("User") != "nonroot":
        raise ValueError(f"{image} must run as the pinned nonroot user")


def inspect(image: str, root: Path = ROOT, *, reference: str | None = None) -> None:
    expected = payload(image, root)
    with tempfile.TemporaryDirectory(prefix="image-inspection-") as work:
        cid = Path(work) / "container"
        try:
            subprocess.run(
                [*DOCKER, "create", "--network=none", "--pull=never", "--cidfile", str(cid),
                 reference or image],
                check=True, stdout=subprocess.DEVNULL,
            )
            container = cid.read_text(encoding="ascii").strip()
            if not re.fullmatch("[0-9a-f]{64}", container):
                raise ValueError("unverified inspection container ID")
            config = subprocess.check_output(
                [*DOCKER, "container", "inspect", "--format={{json .Config}}", container],
            )
            verify_config(image, json.loads(config))
            with subprocess.Popen([*DOCKER, "export", container], stdout=subprocess.PIPE) as proc:
                if proc.stdout is None:
                    raise RuntimeError("missing image export")
                verify_files(image, proc.stdout, expected)
            if proc.returncode:
                raise RuntimeError("image export failed")
        finally:
            # A failed create may already have recorded a container. Never remove by tag.
            if cid.exists():
                owned = cid.read_text(encoding="ascii").strip()
                if not re.fullmatch("[0-9a-f]{64}", owned):
                    raise RuntimeError("unverified container ID. Reconcile before retrying")
                subprocess.run(
                    [*DOCKER, "rm", "--volumes", owned], check=True, stdout=subprocess.DEVNULL,
                )
    print(f"[OK] {image} verified {len(expected)} files and removed the inspection container")


if __name__ == "__main__":
    for tag in IMAGES:
        inspect(tag)
