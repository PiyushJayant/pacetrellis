"""Run destructive, synthetic-only deployment smoke checks and clean them up."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from productivity_intelligence.response_validation import validate_visible_response  # noqa: E402
from productivity_intelligence.tokenization import subject_token, tenant_token  # noqa: E402
from setup.cloud_guard import require_cloud_approval  # noqa: E402
from setup.runtime_probe import _command  # noqa: E402


def create_bindings(identity: dict[str, str]) -> dict[str, str]:
    """Keep the HMAC key out of command arguments and tool payloads."""
    key = os.environ.get("PSEUDONYMIZATION_KEY", "")
    if len(key) < 32 or key.startswith(("change-me", "replace-", "your-")):
        raise ValueError("A configured PSEUDONYMIZATION_KEY is required for smoke tests")
    return {
        **identity,
        "tenant_token": tenant_token(key, identity["tenant_id"]),
        "subject_token": subject_token(key, identity["tenant_id"], identity["subject_id"]),
    }


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def _sanitize_error(exc: BaseException, secrets: tuple[str, ...] = ()) -> str:
    text = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[REDACTED]")
    return text[:300]


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    row = dict(pairs)
    _require(len(row) == len(pairs), "ambiguous Toolbox response fields")
    return row


def decode_rows(value: str) -> list[dict[str, Any]]:
    decoded = json.loads(value, object_pairs_hook=_unique_fields)
    if decoded is None:
        return []
    if isinstance(decoded, dict):
        for key in ("rows", "result", "data"):
            if isinstance(decoded.get(key), list):
                _require(len(decoded) == 1, "ambiguous Toolbox result envelope")
                return decoded[key]
        return [decoded]
    if isinstance(decoded, list):
        return decoded
    raise RuntimeError(f"unexpected Toolbox response type: {type(decoded).__name__}")


def _receipt_id(
    rows: list[dict[str, Any]], tool: str, *, title: str | None = None,
) -> int:
    _require(len(rows) == 1 and isinstance(rows[0], dict), f"{tool} expected one receipt")
    row = rows[0]
    _require("error" not in row, f"{tool} returned a mixed receipt")
    _require(title is None or row.get("title") == title, f"{tool} returned a different title")
    value = row.get("id")
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        value = int(value)
    if type(value) is not int or not 0 < value < 2**63:
        raise RuntimeError(f"{tool} returned an invalid ID")
    return value


def _verify_deleted(reply: str, tool: str, expected: int) -> None:
    rows = decode_rows(reply)
    deleted = _receipt_id(rows, tool)
    _require(set(rows[0]) <= {"id", "title"}, f"{tool} returned a mixed receipt")
    _require(deleted == expected, f"{tool} returned a different deleted ID")


def _verify_readback(rows: list[dict[str, Any]], tool: str, expected: int) -> None:
    ids = [_receipt_id([row], tool) for row in rows]
    _require(ids.count(expected) == 1, f"{tool} expected one matching record")


def identity_token(service_account: str, audience: str) -> str:
    gcloud = shutil.which("gcloud.cmd") or shutil.which("gcloud")
    if not gcloud:
        raise RuntimeError("gcloud executable was not found")
    result = subprocess.run(
        [
            gcloud,
            "auth",
            "print-identity-token",
            f"--impersonate-service-account={service_account}",
            f"--audiences={audience}",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def pop_invoker_token() -> str:
    """Read and clear the optional Cloud Run invoker token for private routes."""
    token = os.environ.pop("ASSISTANT_INVOKER_TOKEN", "").strip()
    if token and any(c.isspace() for c in token):
        raise ValueError("ASSISTANT_INVOKER_TOKEN must not contain whitespace")
    return token


def request_json(
    url: str, *, method: str = "GET", payload: object | None = None, token: str = "",
    invoker_token: str = "",
) -> Any:
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    if invoker_token:
        request.add_unredirected_header("X-Serverless-Authorization", f"Bearer {invoker_token}")
    if token:
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(request, timeout=300) as response:
        if response.geturl() != url:
            raise RuntimeError("Unexpected redirect during candidate verification")
        body = response.read()
    return json.loads(body, object_pairs_hook=_unique_fields) if body else None


def verify_smoke_identity(
    assistant_url: str, expected: dict[str, str], *, invoker_token: str = ""
) -> str:
    """Check the public boundary and the intended principal before synthetic writes."""
    token = os.environ.pop("SMOKE_ID_TOKEN", "").strip()
    if not token or any(c.isspace() for c in token):
        raise ValueError("A fresh SMOKE_ID_TOKEN is required")
    if invoker_token and any(c.isspace() for c in invoker_token):
        raise ValueError("ASSISTANT_INVOKER_TOKEN must not contain whitespace")
    if not assistant_url.startswith("https://"):
        raise ValueError("Authenticated smoke requires an HTTPS candidate URL")
    endpoint = f"{assistant_url.rstrip('/')}/auth/me"
    invoker_kwargs = {"invoker_token": invoker_token} if invoker_token else {}
    try:
        request_json(endpoint, **invoker_kwargs)
    except urllib.error.HTTPError as error:
        if error.code != 401:
            raise
    else:
        raise RuntimeError("Candidate accepted a request without end-user authentication")
    principal = request_json(endpoint, token=token, **invoker_kwargs)
    if not isinstance(principal, dict) or any(principal.get(k) != v for k, v in expected.items()):
        raise RuntimeError("Smoke identity does not match the configured tenant and subject")
    return token


def _verify_chat_events(events: Any, marker: str | None) -> None:
    """Require a matching call, successful data result and separate final model text."""
    tool = "search_notes_semantic" if marker else "get_productivity_trends"
    failure = "Chat did not produce the expected tool-backed answer"
    _require(isinstance(events, list) and len(events) >= 3, failure)
    call = None
    received = False
    for event in events:
        _require(
            isinstance(event, dict)
            and not any(event.get(k) for k in (
                "error", "errorCode", "errorMessage", "error_code", "error_message", "partial",
            ))
            and all(event.get(k) in (None, "STOP") for k in ("finishReason", "finish_reason")),
            failure,
        )
        content = event.get("content") or {}
        parts = content.get("parts") or []
        _require(isinstance(parts, list) and all(isinstance(p, dict) for p in parts), failure)
        for part in parts:
            request = part.get("functionCall") or {}
            response = part.get("functionResponse") or {}
            if request.get("name") == tool:
                _require(call is None and content.get("role") == "model", failure)
                call = request
            if response.get("name") != tool:
                continue
            _require(
                call is not None and not received and response.get("id") == call.get("id")
                and content.get("role") == "user",
                failure,
            )
            payload = response.get("response")
            if not isinstance(payload, dict) or set(payload) != {"result"}:
                raise RuntimeError(failure)
            raw = payload["result"]
            _require(isinstance(raw, str), failure)
            if marker:
                matches = [
                    row for row in decode_rows(raw) if row.get("title") == f"{marker} launch note"
                ]
                _receipt_id(matches, tool)
            else:
                report = json.loads(raw, object_pairs_hook=_unique_fields)
                _require(
                    isinstance(report, dict) and "error" not in report
                    and report.get("scope") == "own_activity"
                    and isinstance(report.get("rows"), list),
                    failure,
                )
            received = True
    final = events[-1].get("content") or {}
    visible = [p for p in final.get("parts") or [] if not p.get("thought")]
    _require(
        received and final.get("role") == "model" and bool(visible)
        and all(
            isinstance(p.get("text"), str)
            and set(p) <= {"text", "thought", "thoughtSignature", "thought_signature"}
            for p in visible
        ),
        failure,
    )
    text = "".join(p["text"] for p in visible)
    _require(not marker or marker.lower() in text.lower(), failure)
    violations = validate_visible_response("notes_agent" if marker else "analytics_agent", text)
    _require(not violations, f"Chat response contract violations: {violations}")


def verify_chat_tool_completion(
    assistant_url: str, marker: str | None, *, user_id: str, token: str,
    invoker_token: str = "",
) -> None:
    # Never give the expected synthetic title to the model in the prompt.
    prompt = (
        "Search my notes for nebula launch monitoring. Include matching note titles."
        if marker
        else "Show my productivity trends for last month."
    )
    session_id = f"session-{uuid.uuid4().hex}"
    session_url = (
        f"{assistant_url.rstrip('/')}/apps/productivity_intelligence/users/"
        f"{user_id}/sessions/{session_id}"
    )
    invoker_kwargs = {"invoker_token": invoker_token} if invoker_token else {}
    primary_error: BaseException | None = None
    cleanup_error: BaseException | None = None
    cleanup_session = True
    try:
        # A lost response can leave a committed session at our run-specific URL.
        try:
            request_json(session_url, method="POST", payload={}, token=token, **invoker_kwargs)
        except urllib.error.HTTPError as exc:
            # An explicit create conflict identifies a pre-existing session.
            cleanup_session = exc.code != 409
            raise
        events = request_json(
            f"{assistant_url.rstrip('/')}/run",
            method="POST",
            token=token,
            payload={
                "appName": "productivity_intelligence",
                "userId": user_id,
                "sessionId": session_id,
                "newMessage": {
                    "role": "user",
                    "parts": [{"text": prompt}],
                },
                "streaming": False,
            },
            **invoker_kwargs,
        )
        _verify_chat_events(events, marker)
    except BaseException as exc:
        primary_error = exc
    finally:
        if cleanup_session:
            try:
                request_json(session_url, method="DELETE", token=token, **invoker_kwargs)
            except Exception as exc:
                cleanup_error = exc
    secrets = (token, invoker_token)
    if primary_error is not None and cleanup_error is not None:
        raise RuntimeError(
            f"Chat smoke failed ({_sanitize_error(primary_error, secrets)}) "
            f"and session cleanup failed ({type(cleanup_error).__name__})"
        ) from None
    if primary_error is not None:
        if isinstance(primary_error, (KeyboardInterrupt, SystemExit)):
            raise primary_error
        raise RuntimeError(
            f"Chat smoke failed ({_sanitize_error(primary_error, secrets)})"
        ) from None
    if cleanup_error is not None:
        raise RuntimeError(
            f"Chat smoke session cleanup failed ({type(cleanup_error).__name__})"
        ) from None


def _check_private_targets(args: argparse.Namespace) -> None:
    """Bind private smoke arguments to the approved services before forwarding either token."""
    if not any(os.getenv(k, "").lower() in {"production", "staging"}
               for k in ("ENVIRONMENT", "COST_PROFILE")):
        return
    user = os.getenv("SMOKE_ID_TOKEN", "")
    invoker = os.getenv("ASSISTANT_INVOKER_TOKEN", "")
    _require(bool(user and invoker and user != invoker)
             and not any(c.isspace() for c in user + invoker),
             "Private smoke requires separate user and invoker credentials")
    scope = {
        "region": "REGION", "dataset": "BIGQUERY_DATASET", "connection": "BIGQUERY_CONNECTION_ID",
        "timezone": "DEFAULT_TIMEZONE", "tenant_id": "DEFAULT_TENANT_ID",
        "demo_subject_id": "DEMO_SUBJECT_ID", "bootstrap_subject": "BOOTSTRAP_IDP_SUBJECT",
    }
    _require(args.auth_mode == "identity_platform" and args.auth_mode == os.getenv("AUTH_MODE")
             and args.analytics_only == (os.getenv("APP_MODE") == "analytics_only")
             and all(getattr(args, key) == os.getenv(var) for key, var in scope.items())
             and args.service_account == (
                 f"{os.environ['ASSISTANT_SA_NAME']}@{args.project}.iam.gserviceaccount.com"
             ), "Private smoke arguments differ from approved configuration")
    flags = (f"--project={args.project}", f"--region={args.region}")
    assistant = _command("gcloud", "run", "services", "describe",
                         os.environ["ASSISTANT_SERVICE_NAME"], *flags, "--format=json")
    candidate, = (item for item in json.loads(assistant)["status"]["traffic"]
                  if item.get("tag") == "candidate")
    toolbox = _command("gcloud", "run", "services", "describe",
                       os.environ["TOOLBOX_SERVICE_NAME"], *flags, "--format=value(status.url)")
    _require(candidate["url"] == args.assistant_url and toolbox == args.toolbox_url,
             "Private smoke endpoints differ from approved services")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--toolbox-url", required=True)
    parser.add_argument("--service-account", required=True)
    parser.add_argument("--assistant-url")
    parser.add_argument("--analytics-only", action="store_true")
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--connection", required=True)
    parser.add_argument("--timezone", required=True)
    parser.add_argument("--auth-mode", required=True, choices=["identity_platform", "disabled"])
    parser.add_argument("--identity-project", required=True)
    parser.add_argument("--bootstrap-subject", required=True)
    parser.add_argument("--tenant-id", required=True)
    parser.add_argument("--demo-subject-id", required=True)
    args = parser.parse_args()

    require_cloud_approval(args.project, "verify", "promote", "runtime-promote", "full")
    if args.identity_project != args.project:
        raise RuntimeError("Identity project differs from the approved cloud project")
    if not args.assistant_url and (args.analytics_only or args.auth_mode == "identity_platform"):
        raise ValueError("A candidate assistant URL is required for this smoke test")
    # Keep offline receipt checks independent of the deployment SDKs. Resolve
    # both clients before any provider lookup or synthetic write.
    from google.cloud import bigquery
    from toolbox_core import ToolboxSyncClient

    _check_private_targets(args)
    marker = f"smoke-{uuid.uuid4().hex}"
    timezone = ZoneInfo(args.timezone)
    deadline_local = (datetime.now(timezone) + timedelta(days=1)).replace(
        hour=16, minute=0, second=0, microsecond=0
    )
    deadline_utc = deadline_local.astimezone(UTC).isoformat().replace("+00:00", "Z")
    if args.auth_mode == "identity_platform":
        issuer = f"https://securetoken.google.com/{args.identity_project}"
        subject_id = uuid.uuid5(
            uuid.UUID("2ea7b872-6bc4-4a37-9a58-75fd18d94086"),
            f"{issuer}\x1f{args.bootstrap_subject}",
        )
    else:
        subject_id = uuid.UUID(args.demo_subject_id)
    bound_identity = {
        "tenant_id": str(uuid.UUID(args.tenant_id)),
        "subject_id": str(subject_id),
    }
    invoker_token = pop_invoker_token()
    invoker_kwargs = {"invoker_token": invoker_token} if invoker_token else {}
    user_token = (
        verify_smoke_identity(args.assistant_url, bound_identity, **invoker_kwargs)
        if args.auth_mode == "identity_platform"
        else ""
    )
    if args.analytics_only:
        verify_chat_tool_completion(
            args.assistant_url, None, user_id=str(subject_id), token=user_token, **invoker_kwargs
        )
        print("[OK] Analytics conversational smoke passed")
        return
    bound_create = create_bindings(bound_identity)
    token = identity_token(args.service_account, args.toolbox_url)
    headers = {"Authorization": f"Bearer {token}"}
    client = ToolboxSyncClient(args.toolbox_url, client_headers=headers)
    event_date = deadline_local.date().isoformat()
    # Register ownership before each write. A missing receipt requires a
    # caller-scoped lookup by the full run-specific title before any delete.
    pending: dict[str, tuple[str, int | None]] = {}
    primary_error: BaseException | None = None
    cleanup_errors: list[str] = []
    secrets = (
        user_token, invoker_token, token, os.environ.get("PSEUDONYMIZATION_KEY", ""),
    )
    checks = "Task CRUD, deletion-safe live analytics, semantic notes, and calendar"
    try:
        create_task = client.load_tool("create_task", bound_params=bound_create)
        update_task = client.load_tool(
            "update_task_status", bound_params=bound_identity
        )
        delete_task = client.load_tool("delete_task", bound_params=bound_identity)
        create_note = client.load_tool("create_note", bound_params=bound_create)
        search_notes = client.load_tool(
            "search_notes_semantic", bound_params=bound_identity
        )
        create_event = client.load_tool("create_event", bound_params=bound_create)
        list_events = client.load_tool("list_events", bound_params=bound_identity)

        task_title = f"{marker} deployment task"
        pending["task"] = (task_title, None)
        task_rows = decode_rows(
            create_task(
                title=task_title,
                description="Synthetic deployment verification record",
                priority="high",
                due_date=deadline_local.date().isoformat(),
                due_at=deadline_utc,
            )
        )
        task_id = _receipt_id(task_rows, "create_task", title=task_title)
        pending["task"] = (task_title, task_id)
        _require(
            str(task_rows[0].get("due_at_local", "")).endswith("16:00"),
            "task due_at_local did not match expected 16:00 local time",
        )
        _require(
            task_rows[0].get("due_timezone") == args.timezone,
            "task due_timezone did not match configured timezone",
        )
        updated = decode_rows(update_task(task_id=task_id, status="done"))
        _require(
            _receipt_id(updated, "update_task_status") == task_id
            and updated[0].get("status") == "done",
            "update_task_status did not persist status=done",
        )

        note_title = f"{marker} launch note"
        pending["note"] = (note_title, None)
        note_rows = decode_rows(
            create_note(
                title=note_title,
                content="Synthetic note about nebula launch readiness and observability",
                tags="smoke,synthetic",
            )
        )
        note_id = _receipt_id(note_rows, "create_note", title=note_title)
        pending["note"] = (note_title, note_id)
        search_result = decode_rows(search_notes(query="nebula launch monitoring"))
        _verify_readback(search_result, "search_notes_semantic", note_id)
        if args.assistant_url:
            verify_chat_tool_completion(
                args.assistant_url, marker, user_id=str(subject_id),
                token=user_token, **invoker_kwargs,
            )

        event_title = f"{marker} verification event"
        pending["event"] = (event_title, None)
        event_rows = decode_rows(
            create_event(
                title=event_title,
                date=event_date,
                time="10:00",
                duration_minutes=30,
                description="Synthetic deployment verification record",
            )
        )
        event_id = _receipt_id(event_rows, "create_event", title=event_title)
        pending["event"] = (event_title, event_id)
        listed_events = decode_rows(list_events(date=event_date))
        _verify_readback(listed_events, "list_events", event_id)

        deleted_task_id = task_id
        _verify_deleted(delete_task(task_id=deleted_task_id), "delete_task", deleted_task_id)
        del pending["task"]

        bq = bigquery.Client(project=args.project)
        connection = f"{args.project}.{args.region}.{args.connection}"
        sql = f"""
        SELECT event_count
        FROM EXTERNAL_QUERY(
          '{connection}',
          '''
          SELECT COUNT(DISTINCT event_type)::bigint AS event_count
          FROM activity_events
          WHERE entity_type = 'task'
            AND entity_id = {deleted_task_id}
            AND tenant_id = '{bound_identity["tenant_id"]}'::uuid
            AND subject_id = '{bound_identity["subject_id"]}'::uuid
            AND event_type IN ('task_completed', 'task_deleted')
            AND is_synthetic
          '''
        )
        """
        for attempt in range(6):
            rows = list(
                bq.query(
                    sql,
                    location=args.region,
                ).result()
            )
            if len(rows) == 1 and type(rows[0].event_count) is int and rows[0].event_count == 2:
                break
            if attempt == 5:
                raise RuntimeError(
                    "deleted task activity was not preserved through federation"
                )
            time.sleep(5)
        missing = decode_rows(delete_task(task_id=deleted_task_id))
        _require(not missing, "deleting a nonexistent task must return an empty/not-found result")
        if args.assistant_url:
            checks += ", ADK tool execution, and final chat response"
    except BaseException as exc:
        primary_error = exc
    finally:
        lookups = {"task": {"status": "all"}, "note": {"tag": ""}, "event": {"date": event_date}}
        for kind, (title, record_id) in reversed(pending.items()):
            tool_name = f"delete_{kind}"
            try:
                if record_id is None:
                    lookup = f"list_{kind}s"
                    read = client.load_tool(lookup, bound_params=bound_identity)
                    rows = decode_rows(read(**lookups[kind]))
                    # A paginated or unauthorized empty list cannot prove absence.
                    matches = [row for row in rows if row.get("title") == title]
                    record_id = _receipt_id(matches, lookup, title=title)
                delete = client.load_tool(tool_name, bound_params=bound_identity)
                _verify_deleted(delete(**{f"{kind}_id": record_id}), tool_name, record_id)
            except Exception as exc:
                cleanup_errors.append(f"{tool_name}:{record_id or 'unknown'}:{type(exc).__name__}")
        try:
            client.close()
        except Exception as exc:
            cleanup_errors.append(f"close:{type(exc).__name__}")

    if primary_error is not None and cleanup_errors:
        raise RuntimeError(
            f"Smoke test failed ({_sanitize_error(primary_error, secrets)}) "
            f"and cleanup failed ({', '.join(cleanup_errors)})"
        ) from None
    if primary_error is not None:
        if isinstance(primary_error, (KeyboardInterrupt, SystemExit)):
            raise primary_error
        raise RuntimeError(
            f"Smoke test failed ({_sanitize_error(primary_error, secrets)})"
        ) from None
    if cleanup_errors:
        raise RuntimeError(
            f"Smoke test checks ran, but cleanup failed ({', '.join(cleanup_errors)})"
        )
    print(f"[OK] {checks} smoke tests passed")


if __name__ == "__main__":
    main()
