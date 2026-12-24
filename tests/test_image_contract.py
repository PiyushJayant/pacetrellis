"""Synthetic archives and a fake local engine exercise CI inspection without Docker."""

import io
import json
import subprocess
import tarfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml

from setup import image_contract as images


def _archive(files, link=None):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as archive:
        for name, data in files:
            member = tarfile.TarInfo(name=name)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
        if link:
            member = tarfile.TarInfo(name=link)
            member.type = tarfile.SYMTYPE
            member.linkname = "/outside"
            archive.addfile(member)
    stream.seek(0)
    return stream


def test_ci_checks_all_built_tags_and_the_complete_requirements_graph():
    workflow = yaml.safe_load((images.ROOT / ".github/workflows/ci.yml").read_text())
    steps = workflow["jobs"]["test"]["steps"]
    commands = [step.get("run", "") for step in steps]
    builds = [cmd for cmd in commands if cmd.startswith("docker build ")]
    assert len(builds) == 4
    assert {cmd.split("-t ")[1].split()[0] for cmd in builds} == set(images.IMAGES)
    assert "python -m setup.image_contract" in commands
    smoke, = [step for step in steps if "from setup.offline_images import smoke" in step.get(
        "run", ""
    )]
    assert "if" not in smoke and not smoke.get("continue-on-error")
    assert "for tag in (images.ASSISTANT, images.MIGRATE):" in smoke["run"]
    assert "smoke(tag, tag)" in smoke["run"]
    audits = [command for command in commands if "pip-audit" in command]
    assert audits == ["pip-audit --strict -r requirements-dev.txt"]
    includes = {
        line.strip() for line in (images.ROOT / "requirements-dev.txt").read_text().splitlines()
        if line.startswith("-r ")
    }
    assert includes == {
        "-r requirements.txt", "-r requirements-setup.txt", "-r requirements-migrate.txt",
    }
    for path in (".dockerignore", ".gcloudignore", ".gitignore"):
        ignored = (images.ROOT / path).read_text().splitlines()
        assert {"runtime-probe.json", "runtime-restore.json", "staging-probe.json",
                "offline-release-evidence.json", "release-manifest.txt"} <= set(ignored)
    exclusions = (images.ROOT / ".dockerignore").read_text().splitlines()
    assert {"**/.env", "**/.env.*", "**/gha-creds-*.json", "**/__pycache__"} <= set(exclusions)


@pytest.mark.parametrize("image", images.IMAGES)
def test_every_packaged_application_file_matches_the_checkout(image):
    files = images.payload(image, images.ROOT)
    if image == images.ASSISTANT:
        assert {"app/main.py", "app/requirements.txt",
                "app/agents/productivity_intelligence/agent.py"} <= files.keys()
    elif image == images.MIGRATE:
        assert {"app/setup/migrate.py", "app/requirements-migrate.txt", "app/setup/seed_demo.sql",
                "app/setup/alloydb_schema.sql", "app/setup/job_guard.py"} <= files.keys()
        assert len([name for name in files if name.startswith("app/setup/migrations/")]) >= 37
    else:
        name = "dispatch.yaml" if "dispatch" in image else "tools.yaml"
        assert files == {f"app/{name}": (images.ROOT / "mcp_toolbox" / name).read_bytes()}
    images.verify_files(image, _archive(files.items()), files)
    # Same size, different bytes. Line-ending changes must fail too.
    changed = {name: b"x" * len(data) for name, data in files.items()}
    with pytest.raises(ValueError, match="differs"):
        images.verify_files(image, _archive(changed.items()), files)
    with pytest.raises(ValueError, match="missing"):
        images.verify_files(image, _archive([]), files)


@pytest.mark.parametrize("name", [
    "app/offline-release-evidence.json", "tmp/staging-probe.json",
    "app/.env", "app/agents/.env.local", "tmp/gha-creds-test.json",
    "root/.config/gcloud/application_default_credentials.json", "tmp/service-account.json",
    "app/dispatch.yaml", "app/toolbox", "app/agents/unreviewed.py", "app/tools.yaml", "../escape",
])
def test_credentials_duplicate_manifests_and_unreviewed_files_are_rejected(name):
    expected = {"app/tools.yaml": b"synthetic"}
    raw = _archive([*expected.items(), (name, b"synthetic")])
    with pytest.raises(ValueError):
        images.verify_files("productivity-toolbox:test", raw, expected)


def test_links_are_never_followed_or_extracted():
    with pytest.raises(ValueError, match="link"):
        images.verify_files("productivity-toolbox:test", _archive([], link="app/tools.yaml"), {})


def test_discovery_cannot_see_an_extra_empty_agent_directory():
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as archive:
        extra = tarfile.TarInfo(name="app/agents/unexpected")
        extra.type = tarfile.DIRTYPE
        archive.addfile(extra)
    stream.seek(0)
    with pytest.raises(ValueError, match="agent directory"):
        images.verify_files(images.ASSISTANT, stream, {})


@pytest.mark.parametrize("image", images.IMAGES)
def test_startup_matches_the_dockerfile_and_has_no_secret_environment(image):
    dockerfile = {
        images.ASSISTANT: "Dockerfile",
        images.MIGRATE: "Dockerfile.migrate",
        "productivity-toolbox:test": "Dockerfile.toolbox",
        "productivity-dispatch-toolbox:test": "Dockerfile.dispatch-toolbox",
    }[image]
    lines = (images.ROOT / dockerfile).read_text().splitlines()
    config = {"WorkingDir": "/app"}
    if image in images.TOOLS:
        config.update(Entrypoint=["/toolbox"], User="nonroot")
    for line in lines:
        if line.startswith(("CMD ", "ENTRYPOINT ")):
            command, value = line.split(" ", 1)
            config[command.title()] = json.loads(value)
    images.verify_config(image, config)
    with pytest.raises(ValueError, match="entrypoint"):
        images.verify_config(image, config | {"Entrypoint": ["/other"]})
    if image in images.TOOLS:
        with pytest.raises(ValueError, match="nonroot"):
            images.verify_config(image, config | {"User": "root"})
    with pytest.raises(ValueError, match="startup"):
        images.verify_config(image, config | {"Cmd": ["--tools-file=/app/other.yaml"]})
    with pytest.raises(ValueError, match="credential") as error:
        images.verify_config(image, config | {"Env": ["ADMIN_DB_PASSWORD=do-not-print"]})
    assert "do-not-print" not in str(error.value)


@pytest.mark.parametrize("failure", ["none", "create", "inspect", "export", "file", "rm"])
def test_never_run_or_pull_and_always_remove_only_our_created_container(monkeypatch, failure):
    image = "productivity-toolbox:test"
    cid = "d" * 64
    calls = []

    def record(command, **kwargs):
        assert command[:3] == list(images.DOCKER)
        args = command[3:]
        calls.append(args[0])
        if args[0] == "create":
            assert args[-1] == image and "--network=none" in args and "--pull=never" in args
            Path(args[args.index("--cidfile") + 1]).write_text(cid)
        elif args[0] == "rm":
            assert args == ["rm", "--volumes", cid]
        else:
            pytest.fail("unexpected local engine command")
        assert kwargs["check"] is True
        if failure == args[0]:
            raise subprocess.CalledProcessError(1, command)

    def metadata(command):
        calls.append("inspect")
        assert command[-1] == cid
        if failure == "inspect":
            raise subprocess.CalledProcessError(1, command)
        return json.dumps({
            "Entrypoint": ["/toolbox"], "WorkingDir": "/app", "User": "nonroot",
            "Cmd": ["--tools-file=/app/tools.yaml", "--address=0.0.0.0", "--port=5000"],
        }).encode()

    def export(command, *, stdout):
        calls.append("export")
        assert command[-2:] == ["export", cid] and stdout == subprocess.PIPE
        files = {} if failure == "file" else images.payload(image, images.ROOT)
        process = MagicMock(stdout=_archive(files.items()), returncode=int(failure == "export"))
        process.__enter__.return_value = process
        return process

    monkeypatch.setattr(images.subprocess, "run", record)
    monkeypatch.setattr(images.subprocess, "check_output", metadata)
    monkeypatch.setattr(images.subprocess, "Popen", export)
    if failure == "none":
        images.inspect(image)
        assert calls == ["create", "inspect", "export", "rm"]
    else:
        with pytest.raises((ValueError, RuntimeError, subprocess.CalledProcessError)):
            images.inspect(image)
    assert calls[0] == "create" and calls[-1] == "rm" and calls.count("rm") == 1
