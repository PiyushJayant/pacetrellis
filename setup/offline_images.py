"""Build and check the four release images with a local Docker Engine and staged inputs."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
import uuid
from pathlib import Path

from setup import image_contract as images
from setup.check_python import BASELINE
from setup.migration_runner import discover_migrations, migration_manifest_sha256

DOCKERFILES = {
    images.ASSISTANT: "Dockerfile",
    images.MIGRATE: "Dockerfile.migrate",
    "productivity-toolbox:test": "Dockerfile.toolbox",
    "productivity-dispatch-toolbox:test": "Dockerfile.dispatch-toolbox",
}
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def docker(*args: str) -> str:
    return subprocess.check_output([*images.DOCKER, *args], text=True).strip()


def toolbox_base(index: bytes) -> str:
    """Authenticate the platform manifest against both Dockerfiles' multi-platform pin."""
    pin = "sha256:" + hashlib.sha256(index).hexdigest()
    for image in images.TOOLS:
        line = (images.ROOT / DOCKERFILES[image]).read_text().splitlines()[0]
        if not line.startswith("FROM ") or not line.endswith("@" + pin):
            raise ValueError("Toolbox index does not match both pinned Dockerfiles")
    matches = [
        item["digest"] for item in json.loads(index)["manifests"]
        if item.get("platform") == {"os": "linux", "architecture": "amd64"}
    ]
    if len(matches) != 1 or not DIGEST.fullmatch(matches[0]):
        raise ValueError("expected exactly one linux/amd64 Toolbox manifest")
    return matches[0]


def stage_wheels(source: Path, hashes: Path, dest: Path) -> None:
    """Copy only the files in an independently reviewed sha256sum manifest."""
    dest.mkdir()
    for line in hashes.read_text(encoding="ascii").splitlines():
        match = re.fullmatch(r"([a-f0-9]{64})  ([a-zA-Z0-9_.+-]+\.whl)", line)
        if not match:
            raise ValueError("invalid wheel manifest")
        digest, name = match.groups()
        path = source / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"missing or linked wheel {name}")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"wheel hash mismatch for {name}")
        with (dest / name).open("xb") as target:
            target.write(data)
    if not any(dest.iterdir()):
        raise ValueError("empty wheel manifest")


def recipe(image: str, base: str) -> str:
    """Change only the local base reference and the dependency transport."""
    lines = (images.ROOT / DOCKERFILES[image]).read_text(encoding="utf-8").splitlines()
    if not re.fullmatch(r"127\.0\.0\.1:1/[a-z0-9-]+:[a-z0-9-]+", base):
        raise ValueError("expected a local base alias")
    for line in lines[1:]:
        if not line or line.startswith(("# ", "WORKDIR ", "EXPOSE ", "CMD ", "ENTRYPOINT ")):
            continue
        if re.fullmatch(r"COPY [a-zA-Z0-9_./-]+ [a-zA-Z0-9_./-]+", line):
            continue
        if line.startswith("RUN ") and image not in images.TOOLS:
            continue
        raise ValueError("unexpected Dockerfile directive")
    if image not in images.TOOLS:
        if sum(line.startswith("RUN ") for line in lines) != 1:
            raise ValueError("unexpected Dockerfile install steps")
        if lines[0] != f"FROM python:{BASELINE}-slim":
            raise ValueError("unexpected Python base")
        req = "requirements.txt" if image == images.ASSISTANT else "requirements-migrate.txt"
        install = f"RUN python -m pip install --no-cache-dir -r {req}"
        lines[lines.index(install)] = (
            "RUN --mount=type=bind,source=wheels,target=/wheels "
            "python -m pip install --disable-pip-version-check --no-cache-dir "
            f"--no-index --find-links=/wheels --only-binary=:all: -r {req}"
        )
    lines[0] = f"FROM {base}"
    return "\n".join(lines) + "\n"


def stage_sources(work: Path) -> None:
    (work / ".dockerignore").write_bytes((images.ROOT / ".dockerignore").read_bytes())
    for image in images.IMAGES:
        for name, data in images.payload(image, images.ROOT).items():
            relative = name.removeprefix("app/").removeprefix("agents/")
            target = work / "mcp_toolbox" / relative if image in images.TOOLS else work / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)


def smoke(image: str, ref: str) -> None:
    run = ("run", "--rm", "--pull=never", "--network=none", "--entrypoint=python", ref, "-B")
    docker(*run, "-m", "pip", "--disable-pip-version-check", "check")
    if image == images.MIGRATE:
        expected = migration_manifest_sha256(discover_migrations(images.ROOT / "setup"))
        docker(*run, "-c", """
from pathlib import Path
import sys
from setup import migrate, privacy_job, lifecycle, cdc_database, cdc_contract
from setup.migration_runner import discover_migrations, migration_manifest_sha256
if migration_manifest_sha256(discover_migrations(Path("setup"))) != sys.argv[1]:
    raise SystemExit("migration manifest mismatch")
""", expected)
        print(f"[OK] migration imports and manifest {expected}")
    else:
        docker(*run, "-c", "import google.adk, uvicorn, toolbox_core, yaml")
    print(f"[OK] {image} dependencies and imports")


def build(image: str, digest: str, work: Path) -> None:
    # A missing alias can only resolve to loopback. Docker's --network flag alone
    # applies to RUN instructions and does not prevent external base resolution.
    prefix = f"127.0.0.1:1/offline-{uuid.uuid4().hex}"
    base, output = prefix + ":base", prefix + ":test"
    (work / "Dockerfile").write_text(recipe(image, base), encoding="utf-8", newline="\n")
    docker("image", "tag", digest, base)
    try:
        docker("build", "--network=none", "--pull=false", "--no-cache", "--platform=linux/amd64",
               "--tag", output, str(work))
        try:
            ref = docker("image", "inspect", "--format={{.Id}}", output)
            if not DIGEST.fullmatch(ref):
                raise ValueError("missing built image ID")
            print(f"[OK] {image} {ref}", flush=True)
            images.inspect(image, reference=ref)
            if image not in images.TOOLS:
                smoke(image, ref)
        finally:
            docker("image", "rm", output)
    finally:
        docker("image", "rm", base)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python-digest", required=True, help="approved Python image digest")
    parser.add_argument("--toolbox-index", type=Path, required=True, help="exact pinned OCI index")
    parser.add_argument("--wheels", type=Path, required=True, help="linux/amd64 wheel directory")
    parser.add_argument("--hashes", type=Path, required=True, help="trusted SHA256SUMS for wheels")
    args = parser.parse_args()
    if not DIGEST.fullmatch(args.python_digest):
        parser.error("expected a full sha256 Python digest")
    toolbox = toolbox_base(args.toolbox_index.read_bytes())
    with tempfile.TemporaryDirectory(prefix="release-images-") as directory:
        root = Path(directory)
        work = root / "context"
        work.mkdir()
        # Keep credentials, configured proxies and remote builders out of the build.
        for key in list(os.environ):
            if key.startswith(("DOCKER_", "BUILDX_", "BUILDKIT_")):
                del os.environ[key]
        os.environ.update(DOCKER_CONFIG=str(root / "config"), DOCKER_BUILDKIT="1",
                          BUILDKIT_PROGRESS="plain")
        for digest in (args.python_digest, toolbox):
            if docker("image", "inspect", "--format={{.Id}}", digest) != digest:
                raise ValueError(f"missing exact local base {digest}")
        version = docker("run", "--rm", "--network=none", "--pull=never",
                         "--entrypoint=python", args.python_digest, "-V")
        if not re.fullmatch(rf"Python {re.escape(BASELINE)}\.\d+", version):
            raise ValueError("unexpected release Python")
        print(f"[OK] {version}, Toolbox {toolbox}", flush=True)
        stage_wheels(args.wheels, args.hashes, work / "wheels")
        stage_sources(work)
        for image in images.IMAGES:
            build(image, toolbox if image in images.TOOLS else args.python_digest, work)


if __name__ == "__main__":
    main()
