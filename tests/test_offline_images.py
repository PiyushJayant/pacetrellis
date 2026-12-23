"""Exercise the offline build with synthetic pins and a recording local engine."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock, call

import pytest

from setup import image_contract as images
from setup import offline_images as offline
from setup.migration_runner import discover_migrations, migration_manifest_sha256

PYTHON = "sha256:" + "1" * 64
TOOLBOX = "sha256:" + "2" * 64
OTHER = "sha256:" + "3" * 64
WHEEL = "example-1.0-py3-none-any.whl"
DATA = b"reviewed wheel"
HASH = hashlib.sha256(DATA).hexdigest()
ALIAS = "127.0.0.1:1/offline-test:base"


@pytest.fixture(autouse=True)
def no_engine(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected subprocess")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(images, "inspect", Mock(side_effect=forbidden))


def pinned_index(root, *digests):
    entries = [
        {"platform": {"os": "linux", "architecture": "arm64"}, "digest": OTHER},
        {"platform": {"os": "windows", "architecture": "amd64"}, "digest": OTHER},
    ]
    entries.extend(
        {"platform": {"os": "linux", "architecture": "amd64"}, "digest": digest}
        for digest in digests
    )
    index = json.dumps({"schemaVersion": 2, "manifests": entries}).encode()
    for image in images.TOOLS:
        path = root / offline.DOCKERFILES[image]
        lines = path.read_text().splitlines()
        lines[0] = lines[0].split("@")[0] + "@sha256:" + hashlib.sha256(index).hexdigest()
        path.write_text("\n".join(lines) + "\n")
    return index


@pytest.fixture
def recipes(tmp_path, monkeypatch):
    for filename in offline.DOCKERFILES.values():
        (tmp_path / filename).write_bytes((images.ROOT / filename).read_bytes())
    monkeypatch.setattr(images, "ROOT", tmp_path)
    return tmp_path


@pytest.mark.parametrize("image", images.TOOLS)
def test_both_toolboxes_must_pin_exact_index_bytes(recipes, image):
    index = pinned_index(recipes, TOOLBOX)
    assert offline.toolbox_base(index) == TOOLBOX
    with pytest.raises(ValueError, match="index"):
        offline.toolbox_base(index + b"\n")
    (recipes / offline.DOCKERFILES[image]).write_text(f"FROM local@{OTHER}\n")
    with pytest.raises(ValueError, match="index"):
        offline.toolbox_base(index)


@pytest.mark.parametrize("digests", [(), (TOOLBOX, OTHER), ("sha256:abc",), ("a" * 64,)])
def test_index_requires_unique_linux_amd64_manifest(recipes, digests):
    with pytest.raises(ValueError, match="linux/amd64"):
        offline.toolbox_base(pinned_index(recipes, *digests))


@pytest.mark.parametrize("line", [
    "", "not-a-digest  test.whl", f"{HASH}  ../test.whl", f"{HASH}  dir\\test.whl",
    f"{HASH}  /test.whl", f"{HASH}  archive.tar.gz", f"{HASH}  missing.whl",
    f"{'0' * 64}  {WHEEL}",
])
def test_wheel_manifest_rejects_unsafe_incomplete_or_changed_inputs(tmp_path, line):
    (tmp_path / WHEEL).write_bytes(DATA)
    manifest = tmp_path / "SHA256SUMS"
    manifest.write_text(line)
    with pytest.raises(ValueError):
        offline.stage_wheels(tmp_path, manifest, tmp_path / "stage")


def test_linked_wheel_is_rejected_even_with_matching_bytes(tmp_path, monkeypatch):
    wheel = tmp_path / WHEEL
    wheel.write_bytes(DATA)
    manifest = tmp_path / "SHA256SUMS"
    manifest.write_text(f"{HASH}  {WHEEL}\n")
    # Creating symlinks can require elevated permissions on Windows.
    monkeypatch.setattr(Path, "is_symlink", lambda path: path == wheel)
    with pytest.raises(ValueError, match="linked wheel"):
        offline.stage_wheels(tmp_path, manifest, tmp_path / "stage")


@pytest.mark.parametrize("image", images.IMAGES)
@pytest.mark.parametrize("directive", [
    "FROM remote:latest", "ADD https://example.invalid/file /tmp/file",
    "RUN echo unexpected", "COPY --from=remote:latest /tool /app/tool",
])
def test_extra_build_directives_are_rejected_before_tagging(recipes, image, directive):
    with (recipes / offline.DOCKERFILES[image]).open("a") as recipe:
        recipe.write(f"\n{directive}\n")
    with pytest.raises(ValueError):
        offline.build(image, PYTHON, recipes)


def test_recipe_requires_loopback_alias_and_reviewed_python_base(recipes):
    with pytest.raises(ValueError):
        offline.recipe(images.ASSISTANT, "registry.invalid/python:local")
    path = recipes / "Dockerfile"
    path.write_text(path.read_text().replace("python:", "other:"))
    with pytest.raises(ValueError):
        offline.recipe(images.ASSISTANT, ALIAS)


@pytest.fixture
def invocation(tmp_path, monkeypatch):
    # Isolate process-wide Docker settings from the runner and the rest of pytest.
    env = {"DOCKER_HOST": "tcp://remote.invalid", "DOCKER_CONTEXT": "remote",
           "DOCKER_CONFIG": "untrusted", "BUILDX_BUILDER": "external",
           "BUILDKIT_HOST": "tcp://remote.invalid"}
    monkeypatch.setattr(os, "environ", env)
    index = tmp_path / "index.json"
    hashes = tmp_path / "SHA256SUMS"
    (tmp_path / WHEEL).write_bytes(DATA)
    (tmp_path / "unreviewed.whl").write_bytes(b"unreviewed")
    hashes.write_text(f"{HASH}  {WHEEL}\n")
    monkeypatch.setattr(sys, "argv", [
        "offline_images", "--python-digest", PYTHON, "--toolbox-index", str(index),
        "--wheels", str(tmp_path), "--hashes", str(hashes),
    ])
    return index


def test_short_python_digest_stops_before_reading_inputs(invocation, monkeypatch):
    monkeypatch.setattr(sys, "argv", [
        "sha256:1234" if arg == PYTHON else arg for arg in sys.argv
    ])
    with pytest.raises(SystemExit) as error:
        offline.main()
    assert error.value.code == 2


@pytest.mark.parametrize("result", ["wrong-base", "Python 3.14.1", "Python 3.15.0rc1"])
def test_preflight_stops_on_unaddressable_digest_or_wrong_python(
    invocation, recipes, monkeypatch, result,
):
    invocation.write_bytes(pinned_index(recipes, TOOLBOX))
    answers = [PYTHON, OTHER] if result == "wrong-base" else [PYTHON, TOOLBOX, result]
    engine = Mock(side_effect=answers)
    monkeypatch.setattr(offline, "docker", engine)
    with pytest.raises(ValueError, match="local base|release Python"):
        offline.main()
    assert engine.call_count == len(answers)


def test_builds_only_reviewed_payloads_with_local_sources_and_isolated_smoke(
    tmp_path, invocation, monkeypatch,
):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    offline.stage_sources(checkout)
    expected = {p.relative_to(checkout).as_posix(): p.read_bytes()
                for p in checkout.rglob("*") if p.is_file()}
    for name in ("main.py", "requirements.txt", "requirements-migrate.txt",
                 "productivity_intelligence/agent.py", "setup/migrate.py",
                 "setup/alloydb_schema.sql", "mcp_toolbox/tools.yaml",
                 "mcp_toolbox/dispatch.yaml", ".dockerignore"):
        assert expected[name] == (images.ROOT / name).read_bytes()
    for name in offline.DOCKERFILES.values():
        (checkout / name).write_bytes((images.ROOT / name).read_bytes())
    invocation.write_bytes(pinned_index(checkout, TOOLBOX))
    monkeypatch.setattr(images, "ROOT", checkout)
    for name in ("credentials.json", "setup/unreviewed.py", "release-manifest.txt"):
        (checkout / name).write_text("excluded")

    commands, builds = [], []
    refs = {image: "sha256:" + hashlib.sha256(image.encode()).hexdigest()
            for image in images.IMAGES}
    inspected = Mock()
    monkeypatch.setattr(images, "inspect", inspected)

    def engine(command, *, text):
        assert text and tuple(command[:3]) == images.DOCKER
        assert command[2].startswith(("unix:///", "npipe:////./pipe/"))
        args = command[3:]
        commands.append(args)
        if args[:2] == ["image", "inspect"]:
            target = args[-1]
            return target if target in (PYTHON, TOOLBOX) else refs[builds[-1][0]]
        if args[:2] in (["image", "tag"], ["image", "rm"]):
            return ""
        if args[0] == "run":
            assert {"--rm", "--network=none", "--pull=never", "--entrypoint=python"} <= set(args)
            return f"Python {offline.BASELINE}.3" if args[-1] == "-V" else ""
        assert args[0] == "build"
        assert {"--network=none", "--pull=false", "--no-cache"} <= set(args)
        assert "--platform=linux/amd64" in args
        work = Path(args[-1])
        assert Path(os.environ["DOCKER_CONFIG"]) == work.parent / "config"
        assert not ({"DOCKER_HOST", "DOCKER_CONTEXT", "BUILDX_BUILDER", "BUILDKIT_HOST"}
                    & os.environ.keys())
        files = {p.relative_to(work).as_posix(): p.read_bytes()
                 for p in work.rglob("*") if p.is_file()}
        recipe = files.pop("Dockerfile").decode()
        assert files.pop(f"wheels/{WHEEL}") == DATA
        assert files == expected
        image = images.IMAGES[len(builds)]
        output = args[args.index("--tag") + 1]
        base = recipe.splitlines()[0].removeprefix("FROM ")
        assert base.startswith("127.0.0.1:1/") and output.startswith("127.0.0.1:1/")
        digest = TOOLBOX if image in images.TOOLS else PYTHON
        assert ["image", "tag", digest, base] in commands
        if image in images.TOOLS:
            assert f"COPY mcp_toolbox/{images.TOOLS[image]} " in recipe
        else:
            assert "--no-index --find-links=/wheels --only-binary=:all:" in recipe
            assert "--mount=type=bind,source=wheels,target=/wheels" in recipe
        builds.append((image, base, output, work))
        return ""

    monkeypatch.setattr(subprocess, "check_output", engine)
    offline.main()
    assert inspected.call_args_list == [call(tag, reference=refs[tag]) for tag in images.IMAGES]
    assert len({base for _, base, _, _ in builds}) == 4
    assert [cmd[-1] for cmd in commands if cmd[:2] == ["image", "rm"]] == [
        alias for _, base, output, _ in builds for alias in (output, base)
    ]
    assert not builds[0][-1].parent.exists()
    checks = [cmd for cmd in commands if cmd[0] == "run" and cmd[-1] != "-V"]
    assert len(checks) == 4
    for image in (images.ASSISTANT, images.MIGRATE):
        pip, imports = [cmd for cmd in checks if refs[image] in cmd]
        assert pip[-4:] == ["-m", "pip", "--disable-pip-version-check", "check"]
        code = imports[imports.index("-c") + 1]
        compile(code, "<smoke>", "exec")
        if image == images.MIGRATE:
            assert "migrate, privacy_job, lifecycle, cdc_database, cdc_contract" in code
            assert "migration_manifest_sha256" in code and "sys.argv[1]" in code
            assert imports[-1] == migration_manifest_sha256(discover_migrations(checkout / "setup"))
        else:
            assert "google.adk" in code and "toolbox_core" in code


@pytest.mark.parametrize("failure", ["build", "inspect", "smoke", "remove"])
def test_cleanup_targets_only_owned_aliases_even_on_failure(tmp_path, monkeypatch, failure):
    def engine(*args):
        if args[0] == failure or (failure == "remove" and args[-1].endswith(":test")
                                  and args[:2] == ("image", "rm")):
            raise RuntimeError(failure)
        return OTHER

    docker = Mock(side_effect=engine)
    monkeypatch.setattr(offline, "docker", docker)
    monkeypatch.setattr(images, "inspect", lambda *a, **kw: engine("inspect"))
    monkeypatch.setattr(offline, "smoke", lambda *a: engine("smoke"))
    with pytest.raises(RuntimeError, match=failure):
        offline.build(images.ASSISTANT, PYTHON, tmp_path)
    tag, build, *_ = docker.call_args_list
    base = tag.args[-1]
    output = build.args[build.args.index("--tag") + 1]
    expected = [base] if failure == "build" else [output, base]
    removals = [c.args[-1] for c in docker.call_args_list if c.args[:2] == ("image", "rm")]
    assert removals == expected
