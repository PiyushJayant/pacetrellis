"""Single-maintainer staging decisions and one-shot Linux process supervision."""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import signal
import stat
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from setup import cloud_guard as guard

SCHEMA = "operation/sole-v1"
REQUEST = "request/sole-v1"
JOURNAL = Path("/var/lib/pacetrellis/operations")
PERMITS = JOURNAL.parent / "permits"
EMERGENCY = {"suspend", "cost-status"}
RELEASE_ACTIONS = {
    "migrate", "deploy", "bootstrap-assistant", "assistant", "toolbox", "verify",
    "lifecycle", "privacy", "staging-probe", "resume",
}
REPOSITORY = "PiyushJayant/pacetrellis"
RELEASE_BRANCH = "main"
DECISION = "APPROVE_STAGING_AND_ACCEPT_SINGLE_MAINTAINER_RISK"


def timestamp(value: str) -> datetime:
    date = datetime.fromisoformat(value)
    if date.utcoffset() != timedelta(0):
        raise ValueError()
    return date


def execution_host() -> str:
    """Pin a request to one persistent machine or one protected workflow invocation."""
    if os.getenv("GITHUB_ACTIONS") == "true":
        ref = f"refs/heads/{RELEASE_BRANCH}"
        workflow = f"{REPOSITORY}/.github/workflows/cloud-validation.yml@{ref}"
        number = os.environ["GITHUB_RUN_NUMBER"]
        if (
            os.environ["GITHUB_WORKFLOW_REF"] != workflow
            or os.environ["GITHUB_REPOSITORY"] != REPOSITORY
            or os.environ["GITHUB_RUN_ATTEMPT"] != "1"
            or os.environ["GITHUB_EVENT_NAME"] != "workflow_dispatch"
            or os.environ["GITHUB_REF"] != ref
            or os.environ["GITHUB_WORKFLOW_SHA"] != os.environ["GITHUB_SHA"]
            or not re.fullmatch("[1-9][0-9]*", number)
        ):
            raise ValueError()
        return f"{workflow}#{number}"
    identity = Path("/etc/machine-id").read_text(encoding="ascii").strip()
    if not re.fullmatch("[a-f0-9]{32}", identity) or not int(identity, 16):
        raise ValueError()
    return "linux:" + hashlib.sha256(identity.encode()).hexdigest()


def validate_decision(
    approval: dict[str, Any], request: dict[str, Any], now: datetime,
) -> datetime:
    """A distinct, later written decision pins the exact bytes of the prepared request."""
    if (
        set(approval) != {
            "schema", "request_sha256", "approver", "issued_at", "decision", "evidence",
        }
        or approval["schema"] != SCHEMA or request["schema"] != REQUEST
        or approval["decision"] != DECISION
        or approval["approver"] != request["operator"]
        or not guard.IDENTIFIER.fullmatch(request["operator"])
        or not guard.SHA256.fullmatch(approval["request_sha256"])
        or request["host"] != execution_host()
        or request["resources"]["ENVIRONMENT"] != "staging"
        or request["resources"]["COST_PROFILE"] != "staging"
    ):
        raise ValueError()
    action = request["action"]
    if action in {"full", "native", "promote", "runtime-promote", "runtime-probe"} or (
        action.startswith("cdc-")
    ):
        raise ValueError()
    hosted = os.getenv("GITHUB_ACTIONS") == "true"
    for field, actions in (
        ("ci_run_id", {"build", "migrate", "deploy", "verify"}),
        ("build_run_id", {"migrate", "deploy", "verify"}),
    ):
        if hosted and action in actions:
            if not re.fullmatch("[1-9][0-9]*", request[field]):
                raise ValueError()
        elif field in request:
            raise ValueError()
    required = {"offline", "window", "owner", "finops", "recovery"}
    if action not in EMERGENCY:
        required.add("billing")
    if action == "build":
        required.add("ci")
    if action in RELEASE_ACTIONS:
        required.update({"ci", "protected_build"})
    evidence = approval["evidence"]
    if (
        not isinstance(evidence, dict) or set(evidence) != required
        or not all(guard.SHA256.fullmatch(v) for v in evidence.values())
        or len(set(evidence.values())) != len(required)
    ):
        raise ValueError()
    prepared = timestamp(request["prepared_at"])
    issued = timestamp(approval["issued_at"])
    cutoff = timestamp(request["cutoff_at"])
    expires = timestamp(request["expires_at"])
    if not prepared < issued <= now < cutoff <= expires <= prepared + timedelta(hours=24):
        raise ValueError()
    cost = request["exposure"]
    if not isinstance(cost, dict) or set(cost) != {
        "accrued_minor", "pending_minor", "estimate_minor", "reserve_minor",
    } or not all(type(v) is int and v >= 0 for v in cost.values()):
        raise ValueError()
    cap, stop = request["spend_cap_minor"], request["stop_at_minor"]
    if type(cap) is not int or type(stop) is not int or not re.fullmatch(
        r"[1-9][0-9]*[A-Z]{3}", request["resources"]["BUDGET_AMOUNT"]
    ):
        raise ValueError()
    if action in EMERGENCY:
        if cap or stop or any(cost.values()) or "observed_at" in request:
            raise ValueError()
    elif (
        not issued - timedelta(minutes=5) <= timestamp(request["observed_at"]) <= prepared
        or cutoff >= expires or cost["estimate_minor"] <= 0 or cost["reserve_minor"] <= 0
        or cost["accrued_minor"] + cost["pending_minor"] + cost["estimate_minor"] >= stop
        or stop + cost["reserve_minor"] > cap
    ):
        raise ValueError()
    return cutoff


def load_request(approval: dict[str, Any]) -> dict[str, Any]:
    data = guard._reviewed_bytes(approval["request_sha256"])
    request = json.loads(data, object_pairs_hook=guard._unique)
    if not isinstance(request, dict):
        raise ValueError()
    return request


def journal_path(digest: str) -> Path:
    uid = getattr(os, "geteuid", lambda: 0)()
    if sys.platform != "linux" or not uid or not guard.SHA256.fullmatch(digest):
        raise ValueError()
    for parent in JOURNAL.parents:
        st = parent.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid or st.st_mode & 0o022:
            raise ValueError()
    st = JOURNAL.lstat()
    if (
        not stat.S_ISDIR(st.st_mode) or st.st_uid != getattr(os, "geteuid", lambda: 0)()
        or stat.S_IMODE(st.st_mode) != 0o700
    ):
        raise ValueError()
    return JOURNAL / (digest + ".jsonl")


def _verify_permit(handle: BinaryIO, digest: str, links: int) -> None:
    info = os.fstat(handle.fileno())
    if (
        not stat.S_ISREG(info.st_mode) or info.st_uid or info.st_nlink != links
        or stat.S_IMODE(info.st_mode) != 0o440 or info.st_size != 64
        or os.pread(handle.fileno(), 65, 0) != digest.encode("ascii")  # type: ignore[attr-defined]
    ):
        raise ValueError()


def open_permit(request: dict[str, Any], digest: str) -> BinaryIO:
    """Only an administrator can recreate a spent root-owned, digest-bound permit."""
    if request["action"] not in EMERGENCY and (
        datetime.now(UTC) - timestamp(request["observed_at"]) > timedelta(minutes=5)
    ):
        raise ValueError()
    path = PERMITS / digest
    directory = PERMITS.lstat()
    if (
        not stat.S_ISDIR(directory.st_mode) or directory.st_uid
        or stat.S_IMODE(directory.st_mode) != 0o770
    ):
        raise ValueError()
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError()
    handle = open(path, "rb", opener=_no_links)
    try:
        _verify_permit(handle, digest, 1)
        return handle
    except BaseException:
        handle.close()
        raise


def _no_links(path: str, flags: int) -> int:
    return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)  # type: ignore[attr-defined]


def preflight(approval: dict[str, Any], request: dict[str, Any]) -> None:
    digest = approval["request_sha256"]
    if journal_path(digest).exists():
        raise ValueError()
    with open_permit(request, digest):
        pass


def require_active(approval: dict[str, Any]) -> None:
    """Repeated child checks must belong to the live supervisor that spent this request."""
    fcntl = importlib.import_module("fcntl")

    path = journal_path(approval["request_sha256"])
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode) or info.st_uid != getattr(os, "geteuid", lambda: 0)()
        or info.st_nlink != 1
        or info.st_mode & 0o077
    ):
        raise ValueError()
    with open(path, "rb", opener=_no_links) as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            pass
        else:
            raise ValueError()
        entry = json.loads(handle.readline(4096), object_pairs_hook=guard._unique)
        if (
            entry["approval"] != os.environ["CLOUD_APPROVAL_SHA256"]
            or entry["event"] != "claimed" or handle.read(1)
        ):
            raise ValueError()
        pid = os.getppid()
        while pid > 1:
            if pid == entry["supervisor"]:
                # An operator-written receipt alone cannot prove consumption.
                permit_fd = int(entry["permit_fd"])
                with Path(f"/proc/{pid}/fd/{permit_fd}").open("rb") as permit:
                    _verify_permit(permit, approval["request_sha256"], 0)
                return
            # The command field in /proc/PID/stat can contain spaces and parentheses.
            pid = int(Path(f"/proc/{pid}/stat").read_bytes().rsplit(b") ", 1)[1].split()[1])
        raise ValueError()


def _write(fd: int, event: str, **fields: Any) -> None:
    row = dict(event=event, utc=datetime.now(UTC).isoformat(), **fields)
    data = (json.dumps(row, sort_keys=True) + "\n").encode()
    if os.write(fd, data) != len(data):
        raise OSError()
    os.fsync(fd)
    if os.getenv("GITHUB_ACTIONS") == "true":
        print(data.decode().strip(), flush=True)


def _stop(group: int) -> None:
    try:
        os.killpg(group, signal.SIGKILL)  # type: ignore[attr-defined]
    except ProcessLookupError:
        pass


def supervise(
    approval: dict[str, Any], request: dict[str, Any], arguments: list[str], cutoff: datetime,
) -> int:
    """Never remove receipts. A failed launch, cancellation or timeout consumes the request."""
    fcntl = importlib.import_module("fcntl")

    path = journal_path(approval["request_sha256"])
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)  # type: ignore[attr-defined]
    try:
        if arguments[0] not in EMERGENCY:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if path.exists():
            raise FileExistsError()
        with open_permit(request, approval["request_sha256"]) as permit:
            return _run(approval, arguments, cutoff, path, directory, permit)
    finally:
        os.close(directory)


def _run(
    approval: dict[str, Any], arguments: list[str], cutoff: datetime,
    path: Path, directory: int, permit: BinaryIO,
) -> int:
    fcntl = importlib.import_module("fcntl")

    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_APPEND, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _write(fd, "claimed", approval=os.environ["CLOUD_APPROVAL_SHA256"],
               supervisor=os.getpid(), request=approval["request_sha256"],
               permit_fd=permit.fileno())
        os.fsync(directory)
        (PERMITS / approval["request_sha256"]).unlink()
        _verify_permit(permit, approval["request_sha256"], 0)
        permits_fd = os.open(PERMITS, os.O_RDONLY | os.O_DIRECTORY)  # type: ignore[attr-defined]
        try:
            os.fsync(permits_fd)
        finally:
            os.close(permits_fd)
        script = "deploy.sh" if arguments[0] in EMERGENCY else "cloud_operations.sh"
        if datetime.now(UTC) >= cutoff:
            _write(fd, "expired")
            return 124
        child = subprocess.Popen(
            ["bash", str(guard.ROOT / "setup" / script), *arguments],
            start_new_session=True,
        )
        try:
            result = child.wait(timeout=max(0, (cutoff - datetime.now(UTC)).total_seconds()))
        except subprocess.TimeoutExpired:
            _stop(child.pid)
            child.wait()
            _write(fd, "timeout")
            return 124
        except BaseException:
            _stop(child.pid)
            child.wait()
            _write(fd, "interrupted")
            raise
        _write(fd, "finished", exit_code=result)
        return result
    finally:
        os.close(fd)


def main(args: list[str]) -> int:
    if not args or args[0] in {"plan", "help"} or args[0].endswith("-plan"):
        raise ValueError()
    data = guard._reviewed_bytes(os.environ["CLOUD_APPROVAL_SHA256"])
    approval = json.loads(data, object_pairs_hook=guard._unique)
    request = load_request(approval)
    cutoff = validate_decision(approval, request, datetime.now(UTC))
    if (
        request["operator"] != guard._operator() or request["action"] != args[0]
        or (args[0] == "suspend" and (
            request["target"] not in ("", "first-install")
            or args[1:] != ([request["target"]] if request["target"] else [])
        ))
        or request["release"] != guard._release()
        or request["config_sha256"] != hashlib.sha256(
            (guard.ROOT / ".env").read_bytes()
        ).hexdigest()
    ):
        raise ValueError()
    return supervise(approval, request, args, cutoff)


if __name__ == "__main__":
    if sys.platform != "linux":
        sys.exit("A trusted Linux operator host is required.")

    def interrupt(signum: int, frame: Any) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGHUP, interrupt)  # type: ignore[attr-defined]
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, RecursionError,
            subprocess.SubprocessError, OverflowError, KeyboardInterrupt):
        sys.exit("Single-maintainer request unavailable, consumed, interrupted or out of scope.")
