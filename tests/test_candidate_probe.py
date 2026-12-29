"""Synthetic candidate responses only. Never invoke network, gcloud or Git."""

import hashlib
import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from setup import candidate_probe as probe

SHA = "a" * 40
DIGEST = "sha256:" + "b" * 64
HOST = "candidate---assistant.example.run.app"
TOKEN = "synthetic.token.only"
BOOKING = {
    "booking_id": "11111111-1111-4111-8111-111111111111", "title": "private title",
    "description": "private description", "start": "2027-02-03T00:00:00Z",
    "timezone": "UTC", "duration_minutes": 60, "state": "pending", "event_id": None,
    "expires_at": "2027-01-01T00:05:00Z",
    "study": {"goal_id": "22222222-2222-4222-8222-222222222222", "task_id": 123456, "version": 1},
}
TASK = {"task_id": 5195904627639181, "title": "private lesson", "status": "in_progress"}
GOAL = {
    "goal_id": "33333333-3333-4333-8333-333333333333", "run_id": None, "version": 1,
    "outcome": "private outcome", "state": "active", "deadline": "2027-01-14T03:00:00Z",
    "done_count": 0, "total": 3, "blocker": None, "checks_left": 4,
}
APPROVAL = {
    "approval_id": "44444444-4444-4444-8444-444444444444", "operation": "update_tasks_status",
    "ids": [7, 9], "state": "pending", "status": "done", "expires_at": "2027-01-01T00:05:00Z",
    "targets": [
        {"id": 7, "title": "First task", "kind": "task"},
        {"id": 9, "title": None, "kind": None},
    ],
}
WATCH = {
    "source": "task", "muted": True, "timezone": "UTC",
    "quiet_start": "21:00", "quiet_end": "07:00",
}
PAYLOADS = {
    "/api/console/overview": {"goals": [GOAL], "updated_at": "2026-12-20T00:00:00Z"},
    "/api/approvals": {"approvals": [APPROVAL]},
    "/api/watches": {"subscriptions": [WATCH]},
    "/api/bookings": {"bookings": [BOOKING]},
    "/api/console/tasks": {"tasks": [TASK], "next_before_id": None},
}


@pytest.mark.parametrize("value,accepted", [(2**53 - 1, True), (2**53, False), (True, False)])
def test_browser_identifiers_and_versions_round_trip(value, accepted):
    assert probe._approval(
        dict(APPROVAL, ids=[value], targets=[{"id": value, "title": "Task", "kind": "task"}])
    ) is accepted
    assert probe._goal(dict(GOAL, version=value)) is accepted
    assert probe._tasks([dict(TASK, task_id=value)], None) is accepted
    for field in ("task_id", "version"):
        study = {**BOOKING["study"], field: value}
        assert probe._booking(dict(BOOKING, study=study)) is accepted


@pytest.mark.parametrize(
    "targets,accepted",
    [
        (None, True),
        ([{"id": 9, "title": "b", "kind": "task"}, {"id": 7, "title": "a", "kind": "task"}], False),
        (
            [{"id": 7, "title": "x" * 181, "kind": "task"}, {"id": 9, "title": None, "kind": None}],
            False,
        ),
        ([{"id": 7, "title": "a", "kind": "bad"}, {"id": 9, "title": None, "kind": None}], False),
        ([{"id": 7, "title": "a", "kind": "task"}], False),
        (
            [
                {"id": 7, "title": "a", "kind": "task", "extra": 1},
                {"id": 9, "title": None, "kind": None},
            ],
            False,
        ),
    ],
)
def test_approval_targets_contract(targets, accepted):
    assert probe._approval(dict(APPROVAL, targets=targets)) is accepted
    base = {k: v for k, v in APPROVAL.items() if k != "targets"}
    assert probe._approval(base) is True


@pytest.fixture
def fake(approved_operation, monkeypatch, tmp_path):
    for name, value in {
        **probe.GATES,
        "CLOUD_APPROVED_ACTION": "runtime-probe", "CLOUD_APPROVED_PROJECT": "test-project",
        "SMOKE_ID_TOKEN": TOKEN, "ASSISTANT_INVOKER_TOKEN": "synthetic.invoker",
        "STAGING_SMOKE_ID_TOKEN": "synthetic.staging",
        "STAGING_ASSISTANT_INVOKER_TOKEN": "synthetic.staging.invoker",
        "GOOGLE_CLOUD_PROJECT": "test-project",
        "REGION": "us-central1",
        "AR_REPO": "test-repo",
        "ASSISTANT_SERVICE_NAME": "assistant",
        "TOOLBOX_SERVICE_NAME": "toolbox",
        "MIGRATION_JOB_NAME": "migrate",
        "GITHUB_SHA": SHA,
        "PROBE_MAX_READ_LATENCY_MS": "2000",
    }.items():
        monkeypatch.setenv(name, value)
    registry = "us-central1-docker.pkg.dev/test-project/test-repo"
    names = ("assistant", "toolbox", "migrate", "toolbox-dispatch")
    images = "".join(f"{registry}/{name}@{DIGEST}\n" for name in names)
    (tmp_path / "release-manifest.txt").write_text(f"{SHA}\n{images}", newline="\n")
    monkeypatch.setattr(probe, "ROOT", tmp_path)
    monkeypatch.setattr(probe, "discover_migrations", lambda _: [])
    candidate = {"revisionName": "assistant-001", "url": f"https://{HOST}", "tag": "candidate"}

    def command(args, **kwargs):
        assert TOKEN not in str(args)
        assert not {
            "SMOKE_ID_TOKEN", "ASSISTANT_INVOKER_TOKEN",
            "STAGING_SMOKE_ID_TOKEN", "STAGING_ASSISTANT_INVOKER_TOKEN",
        }.intersection(kwargs["env"])
        if args[0] == "git":
            return MagicMock(stdout=SHA if "HEAD" in args else "")
        assert "--project=test-project" in args
        if "services" in args:
            return MagicMock(stdout=json.dumps({"status": {"traffic": [candidate]}}))
        return MagicMock(stdout=DIGEST)

    monkeypatch.setattr(probe.subprocess, "run", command)
    http = MagicMock()
    monkeypatch.setattr(probe, "HTTPSConnection", http)
    conn = http.return_value
    response = conn.getresponse.return_value
    response.status = 200
    response.headers.get_content_type.return_value = "application/json"
    response.read.side_effect = [json.dumps(d).encode() for d in PAYLOADS.values()]
    return candidate, http


def test_plan_has_no_cloud_or_credential_dependency(monkeypatch, capsys):
    monkeypatch.setattr(probe, "_command", lambda *_: pytest.fail("external command"))
    monkeypatch.setattr(sys, "argv", ["candidate_probe"])
    probe.main()
    result = json.loads(capsys.readouterr().out)
    assert result["mode"] == "plan" and not result["cloud_accessed"] and not result["passed"]
    assert result["checks"] == [] and len(result["migration_manifest_sha256"]) == 64


def test_probe_preflights_and_reserves_external_evidence_before_execution(monkeypatch, tmp_path):
    path = tmp_path / "probe.json"

    def run(execute):
        assert execute and path.read_bytes() == b""
        if os.name == "posix":
            assert path.stat().st_mode & 0o777 == 0o600
        return {"passed": True}

    called = MagicMock(side_effect=run)
    monkeypatch.setattr(probe, "probe", called)
    argv = ["probe", "--check-evidence", "--evidence", str(path)]
    monkeypatch.setattr(sys, "argv", argv)
    probe.main()
    called.assert_not_called()
    assert not path.exists()
    argv[1] = "--execute"
    probe.main()
    assert json.loads(path.read_text()) == {"passed": True}
    previous = path.read_bytes()
    with pytest.raises(SystemExit) as stop:
        probe.main()
    assert stop.value.code == 2 and path.read_bytes() == previous
    called.assert_called_once_with(True)


def test_probe_does_not_overwrite_a_file_claimed_after_preflight(monkeypatch, tmp_path):
    path = tmp_path / "raced.json"
    validate = probe._destination

    def race(output, name):
        result = validate(output, name)
        result.write_text("pre-existing")
        return result

    monkeypatch.setattr(probe, "_destination", race)
    monkeypatch.setattr(probe, "probe", lambda _: pytest.fail("provider called"))
    monkeypatch.setattr(sys, "argv", ["probe", "--execute", "--evidence", str(path)])
    with pytest.raises(SystemExit) as stop:
        probe.main()
    assert stop.value.code == 2 and path.read_text() == "pre-existing"


@pytest.mark.parametrize("name", [
    ".env", "subdir/new.json", "staging-probe.json", ".git/config.json", "../escape.json",
    "runtime-restore.json", "release-manifest.txt",
])
def test_probe_rejects_unsafe_checkout_outputs_before_any_command(monkeypatch, tmp_path, name):
    root = tmp_path / "checkout"
    (root / "subdir").mkdir(parents=True)
    (root / ".git").mkdir()
    monkeypatch.setattr(probe, "ROOT", root)
    monkeypatch.setattr(probe, "probe", lambda _: pytest.fail("provider called"))
    path = root / name
    for flag in ("--execute", "--check-evidence"):
        monkeypatch.setattr(sys, "argv", ["probe", flag, "--evidence", str(path)])
        with pytest.raises(SystemExit) as stop:
            probe.main()
        assert stop.value.code == 2
    assert not path.exists()


def test_probe_pins_target_and_emits_only_sanitized_measurements(fake, tmp_path):
    _, http = fake
    result = probe.probe(True)
    assert result["passed"] and result["failure"] is None
    assert result["release_sha"] == SHA and result["candidate_revision"] == "assistant-001"
    digest = hashlib.sha256((tmp_path / "release-manifest.txt").read_bytes()).hexdigest()
    assert result["schema_version"] == 2 and result["release_manifest_sha256"] == digest
    for sensitive in (
        TOKEN, HOST, "UTC", "private", "test-project", DIGEST,
        BOOKING["booking_id"], BOOKING["study"]["goal_id"], str(TASK["task_id"]),
    ):
        assert sensitive not in str(result)
    assert [check["path"] for check in result["checks"]] == list(PAYLOADS)
    assert http.call_count == http.return_value.close.call_count == 5
    http.assert_called_with(HOST, timeout=5)
    for call, path in zip(http.return_value.request.call_args_list, probe.PATHS, strict=True):
        assert call.args == ("GET", path)
        assert call.kwargs["headers"]["Authorization"] == "Bearer " + TOKEN


@pytest.mark.parametrize(
    "payload",
    [
        {"bookings": [BOOKING] * 51},
        {"bookings": [dict(BOOKING, state="approved", event_id=99)]},
        {"bookings": [dict(BOOKING, timezone="Invalid/Test")]},
        {"bookings": [dict(BOOKING, start="2027-01-01T00:00:00")]},
        {"bookings": [dict(BOOKING, duration_minutes=True)]},
        {"bookings": [dict(BOOKING, study=dict(BOOKING["study"], task_id=False))]},
        {"bookings": [dict(BOOKING, tenant_id="private")]},
        {"tasks": [TASK]},
        {"tasks": [dict(TASK, task_id=2**53)], "next_before_id": None},
        {"tasks": [dict(TASK, status="done")], "next_before_id": None},
        {"tasks": [TASK, TASK], "next_before_id": None},
        {"tasks": [TASK], "next_before_id": TASK["task_id"]},
        {"tasks": [dict(TASK, task_id=i) for i in range(21, 0, -1)], "next_before_id": 1},
    ],
)
def test_invalid_inbox_or_task_page_stops_probe_without_content(fake, payload):
    path = "/api/bookings" if "bookings" in payload else "/api/console/tasks"
    responses = {**PAYLOADS, path: payload}
    fake[1].return_value.getresponse.return_value.read.side_effect = [
        json.dumps(data).encode() for data in responses.values()
    ]
    result = probe.probe(True)
    assert not result["passed"] and result["failure"] == "response"
    assert result["checks"][-1]["path"] == path
    assert "private" not in str(result) and BOOKING["booking_id"] not in str(result)


def test_empty_lists_chat_booking_and_task_page_cursor_are_supported():
    for bookings in ([], [dict(BOOKING, study=None)]):
        assert probe._shape("/api/bookings", json.dumps({"bookings": bookings}).encode())
    for tasks, cursor in (([], None), ([dict(TASK, task_id=i) for i in range(20, 0, -1)], 1)):
        body = json.dumps({"tasks": tasks, "next_before_id": cursor}).encode()
        assert probe._shape("/api/console/tasks", body)


@pytest.mark.parametrize("key,rows", [
    ("goals", [dict(GOAL, tenant_id="private")]),
    ("goals", [dict(GOAL, deadline="2027-01-01")]),
    ("goals", [dict(GOAL, checks_left=True)]),
    ("goals", [GOAL, GOAL]),
    ("approvals", [dict(APPROVAL, ids=[True])]),
    ("approvals", [dict(APPROVAL, ids=[5, 5])]),
    ("approvals", [dict(APPROVAL, operation="update_task_status")]),
    ("approvals", [dict(APPROVAL, operation="delete_tasks")]),
    ("approvals", [dict(APPROVAL, status="unknown")]),
    ("approvals", [dict(APPROVAL, expires_at="2027-01-01")]),
    ("approvals", [dict(APPROVAL, subject="private")]),
    ("subscriptions", [WATCH, WATCH]),
    ("subscriptions", [dict(WATCH, timezone="Invalid/Test")]),
    ("subscriptions", [dict(WATCH, quiet_start=None)]),
    ("subscriptions", [dict(WATCH, quiet_end="24:00")]),
    ("bookings", [BOOKING, BOOKING]),
])
def test_invalid_scoped_rows_fail_without_recording_contents(fake, key, rows):
    path, = [path for path, payload in PAYLOADS.items() if key in payload]
    responses = {**PAYLOADS, path: {**PAYLOADS[path], key: rows}}
    fake[1].return_value.getresponse.return_value.read.side_effect = [
        json.dumps(data).encode() for data in responses.values()
    ]
    result = probe.probe(True)
    assert not result["passed"] and result["failure"] == "response"
    assert result["checks"][-1]["path"] == path
    assert "private" not in str(result) and APPROVAL["approval_id"] not in str(result)


def test_ambiguous_json_never_qualifies(fake):
    fake[1].return_value.getresponse.return_value.read.side_effect = [
        b'{"goals":"private","goals":[],"updated_at":"2026-12-20T00:00:00Z"}'
    ]
    result = probe.probe(True)
    assert not result["passed"] and result["failure"] == "response"
    assert len(result["checks"]) == 1 and "private" not in str(result)


@pytest.mark.parametrize("gate", [
    *probe.GATES, "SMOKE_ID_TOKEN", "ASSISTANT_INVOKER_TOKEN", "PROBE_MAX_READ_LATENCY_MS",
    "CLOUD_APPROVED_PROJECT", "CLOUD_APPROVED_ACTION",
])
def test_missing_gate_rejects_before_network(fake, monkeypatch, gate):
    monkeypatch.delenv(gate)
    result = probe.probe(True)
    assert result["failure"] == "gate" and not result["cloud_accessed"]
    fake[1].assert_not_called()


@pytest.mark.parametrize(
    "bad",
    [
        "https://evil.com",
        "https://candidate---app.run.app/path",
        "https://candidate---app.run.app@evil.com",
    ],
)
def test_untrusted_target_is_never_contacted(fake, bad):
    fake[0]["url"] = bad
    assert probe.probe(True)["failure"] == "candidate"
    fake[1].assert_not_called()


@pytest.mark.parametrize("key", [SHA, DIGEST])
def test_different_release_or_registry_digest_blocks_token_forwarding(fake, tmp_path, key):
    manifest = tmp_path / "release-manifest.txt"
    manifest.write_text(manifest.read_text().replace(key, key[:-1] + "c"), newline="\n")
    assert probe.probe(True)["failure"] == "candidate"
    fake[1].assert_not_called()


def test_stale_revision_digest_blocks_probe(fake, monkeypatch):
    original = probe._command

    def changed(*args):
        return DIGEST[:-1] + "c" if "revisions" in args else original(*args)

    monkeypatch.setattr(probe, "_command", changed)
    assert probe.probe(True)["failure"] == "candidate"
    fake[1].assert_not_called()


@pytest.mark.parametrize("drift", ["checkout", "staged", "untracked", "commit"])
def test_probe_rejects_checkout_drift_before_cloud(fake, monkeypatch, drift):
    original = probe._command

    def changed(*args):
        assert args[0] == "git"
        if "status" in args:
            return {"staged": "M  app.py", "untracked": "?? new.py"}.get(drift, "")
        if "--show-prefix" in args and drift == "checkout":
            return "other/"
        return original(*args)

    if drift == "commit":
        monkeypatch.setenv("GITHUB_SHA", "b" * 40)
    monkeypatch.setattr(probe, "_command", changed)
    result = probe.probe(True)
    assert result["failure"] == "release" and not result["cloud_accessed"]
    fake[1].assert_not_called()


@pytest.mark.parametrize("change", ["missing", "wrong_name", "retagged"])
def test_dispatch_image_is_part_of_the_release_contract(fake, tmp_path, change):
    manifest = tmp_path / "release-manifest.txt"
    lines = manifest.read_text().splitlines()
    if change == "missing":
        lines.pop()
    elif change == "wrong_name":
        lines[-1] = lines[1]
    else:
        lines[-1] = lines[-1][:-1] + "c"
    manifest.write_text("\n".join(lines) + "\n", newline="\n")
    assert probe.probe(True)["failure"] == "candidate"
    fake[1].assert_not_called()


def test_oversized_body_fails_without_storing_user_content(fake):
    read = fake[1].return_value.getresponse.return_value.read
    read.side_effect = [b"x" * (probe.LIMIT + 1)]
    result = probe.probe(True)
    assert result["failure"] == "response"
    read.assert_called_once_with(probe.LIMIT + 1)
    assert len(json.dumps(result)) < 2048


def test_redirect_is_rejected_and_evidence_has_no_sensitive_details(fake, monkeypatch, tmp_path):
    fake[1].return_value.getresponse.return_value.status = 302
    path = tmp_path / "runtime-probe.json"
    monkeypatch.setattr(sys, "argv", ["probe", "--execute", "--evidence", str(path)])
    with pytest.raises(SystemExit) as stop:
        probe.main()
    assert stop.value.code == 1
    assert json.loads(path.read_text())["failure"] == "response"
    assert fake[1].call_count == 1
    assert TOKEN not in path.read_text()


def test_rejects_tag_change_between_requests(fake):
    def change(*args):
        fake[0]["revisionName"] = "assistant-002"

    fake[1].return_value.close.side_effect = change
    assert probe.probe(True)["failure"] == "candidate_changed"


def test_rejects_crlf_manifest_before_registry_lookup(fake, tmp_path, monkeypatch):
    manifest = tmp_path / "release-manifest.txt"
    manifest.write_bytes(manifest.read_bytes().replace(b"\n", b"\r\n"))
    lookup = MagicMock()
    monkeypatch.setattr(probe, "_command", lookup)
    with pytest.raises(ValueError):
        probe._candidate(SHA)
    lookup.assert_not_called()
    fake[1].assert_not_called()


def test_rejects_manifest_byte_drift_even_if_digests_match(fake, tmp_path):
    manifest = tmp_path / "release-manifest.txt"
    original = manifest.read_bytes()

    def change():
        manifest.write_bytes(original.rstrip())

    fake[1].return_value.close.side_effect = change
    assert probe.probe(True)["failure"] == "candidate_changed"


def test_rejects_latency_violation(fake, monkeypatch):
    monkeypatch.setattr(probe.time, "monotonic", iter([0, 3]).__next__)
    result = probe.probe(True)
    assert result["failure"] == "latency" and result["checks"][0]["latency_ms"] == 3000


def test_rejects_body_and_sanitizes_transport_exception(fake):
    read = fake[1].return_value.getresponse.return_value.read
    read.side_effect = [b'{"tenant_id":"sensitive"}', TimeoutError("sensitive")]
    for reason in ("response", "transport"):
        result = probe.probe(True)
        assert result["failure"] == reason and "sensitive" not in str(result)


def test_candidate_probe_requires_billing_check():
    source = Path("setup/cloud_operations.sh").read_text()
    command = source.split("\n  runtime-probe)\n")[1].split(";;")[0]
    assert command.index("verify_billing_and_approval") < command.index("--execute")
    assert "export -n SMOKE_ID_TOKEN" in command
    assert "$SMOKE_ID_TOKEN" not in source


def test_abbreviated_execute_cannot_start_probe(fake, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["candidate_probe", "--ex"])
    with pytest.raises(SystemExit) as stop:
        probe.main()
    assert stop.value.code == 2
    fake[1].assert_not_called()


def test_cloud_sdk_launcher_is_resolved_before_execution(monkeypatch):
    run = MagicMock(return_value=MagicMock(stdout="ok"))
    monkeypatch.setattr(probe.subprocess, "run", run)
    monkeypatch.setattr(probe.shutil, "which", lambda name: "sdk/bin/" + name)
    assert probe._command("gcloud", "version") == "ok"
    assert run.call_args.args[0] == ("sdk/bin/gcloud.cmd", "version")


def test_private_invoker_token_forwarded_without_leaking_to_gcloud_or_evidence(fake, monkeypatch):
    _, http = fake
    invoker = "synthetic.invoker.token"
    monkeypatch.setenv("ASSISTANT_INVOKER_TOKEN", invoker)
    orig_run = probe.subprocess.run

    def checked_run(args, **kwargs):
        assert "ASSISTANT_INVOKER_TOKEN" not in kwargs["env"]
        assert invoker not in str(args)
        return orig_run(args, **kwargs)

    monkeypatch.setattr(probe.subprocess, "run", checked_run)
    result = probe.probe(True)
    assert result["passed"] and invoker not in str(result)
    for call in http.return_value.request.call_args_list:
        assert call.kwargs["headers"]["Authorization"] == "Bearer " + TOKEN
        assert call.kwargs["headers"]["X-Serverless-Authorization"] == "Bearer " + invoker
    monkeypatch.setenv("ASSISTANT_INVOKER_TOKEN", "bad token")
    rejected = probe.probe(True)
    assert not rejected["passed"] and rejected["failure"] == "gate"
