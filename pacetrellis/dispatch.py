"""Private Cloud Run application for Scheduler and Cloud Tasks. Disabled by default."""

import asyncio
import base64
import json
import logging
import os
import re
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import partial
from uuid import UUID

import google.auth
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from google.auth.exceptions import GoogleAuthError, TransportError
from google.auth.transport.requests import AuthorizedSession
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2 import id_token
from pydantic import Field

from pacetrellis import runtime_store
from pacetrellis.api_types import ApiModel
from pacetrellis.config import settings
from pacetrellis.config_values import boolean
from pacetrellis.observability import (
    configure_logging,
    request_observability_middleware,
)
from pacetrellis.resource_names import QUEUE_ID
from pacetrellis.runtime_tracing import queue_headers, runtime_span

_LOG = logging.getLogger(__name__)
_ORIGIN = r"https://(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+run\.app"
_TERMINAL = {"completed", "duplicate", "stale", "failed", "denied"}


@dataclass(frozen=True)
class DispatchConfig:
    dispatch_worker_url: str
    queue: str
    scheduler_invoker_sa_email: str
    tasks_invoker_sa_email: str

    @classmethod
    def load(cls):
        flag = "ENABLE_WORKFLOW_DISPATCH"
        try:
            enabled = boolean(flag, os.getenv(flag, "false"))
        except ValueError:
            raise HTTPException(500, "Invalid ENABLE_WORKFLOW_DISPATCH") from None
        if not enabled:
            raise HTTPException(404, "Dispatch disabled")
        project = settings.google_cloud_project
        region = settings.region
        dispatch_worker_url = os.getenv("DISPATCH_URL", "")
        scheduler_invoker_sa_email = os.getenv("DISPATCH_SCHEDULER_SA", "")
        tasks_invoker_sa_email = os.getenv("DISPATCH_TASKS_SA", "")
        queue = os.getenv("DISPATCH_QUEUE", "")
        account = rf"[a-z][a-z0-9-]{{4,28}}[a-z0-9]@{re.escape(project)}\.iam\.gserviceaccount\.com"
        if not (
            os.getenv("ENVIRONMENT", "").strip() == "production"
            and os.getenv("COST_PROFILE", "").strip().lower() not in {"staging", "local"}
            and settings.app_mode == "full"
            and settings.auth_mode == "identity_platform"
            and re.fullmatch(_ORIGIN, dispatch_worker_url)
            and re.fullmatch(_ORIGIN, settings.toolbox_url)
            and settings.toolbox_url == settings.toolbox_audience
            and dispatch_worker_url != settings.toolbox_url
            and re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", project)
            and re.fullmatch(r"[a-z]+-[a-z]+[0-9]+", region)
            and re.fullmatch(QUEUE_ID, queue)
            and re.fullmatch(account, scheduler_invoker_sa_email)
            and re.fullmatch(account, tasks_invoker_sa_email)
            and scheduler_invoker_sa_email != tasks_invoker_sa_email
        ):
            raise HTTPException(500, "Invalid dispatch configuration")
        return cls(
            dispatch_worker_url,
            f"projects/{project}/locations/{region}/queues/{queue}",
            scheduler_invoker_sa_email,
            tasks_invoker_sa_email,
        )


class Scan(ApiModel):
    limit: int = Field(default=10, ge=1, le=20, strict=True)


class Work(ApiModel):
    job_id: UUID


@asynccontextmanager
async def _lifespan(app: FastAPI):
    configure_logging()
    yield


app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, lifespan=_lifespan)
app.middleware("http")(request_observability_middleware)


@app.exception_handler(RequestValidationError)
async def _invalid(request: Request, exc: RequestValidationError):
    return JSONResponse({"detail": "Invalid dispatch request"}, status_code=422)


def _retry() -> HTTPException:
    return HTTPException(503, "Retry dispatch later", headers={"Retry-After": "5"})


def _verify(token: str, audience: str):
    return id_token.verify_oauth2_token(
        token, partial(GoogleRequest(), timeout=5), audience=audience
    )


async def _authenticate(request: Request, *, scan: bool) -> DispatchConfig:
    cfg = DispatchConfig.load()
    headers = request.headers.getlist("authorization")
    scheme, _, token = headers[0].partition(" ") if len(headers) == 1 else ("", "", "")
    if scheme.lower() != "bearer" or not token or len(token) > 8192:
        raise HTTPException(401, "Missing service identity")
    try:
        claims = await asyncio.wait_for(
            asyncio.to_thread(_verify, token, cfg.dispatch_worker_url), timeout=8
        )
    except (TimeoutError, TransportError):
        raise _retry() from None
    except (GoogleAuthError, ValueError, KeyError, TypeError):
        raise HTTPException(401, "Invalid service identity") from None
    if (
        claims.get("email_verified") is not True
        or claims.get("email")
        != (cfg.scheduler_invoker_sa_email if scan else cfg.tasks_invoker_sa_email)
        or claims.get("aud") != cfg.dispatch_worker_url
        or claims.get("iss") not in ("accounts.google.com", "https://accounts.google.com")
        or type(claims.get("exp")) is not int
        or claims["exp"] <= time.time()
    ):
        raise HTTPException(403, "Service identity denied")
    return cfg


def _command(operation: str, payload: dict) -> dict:
    with runtime_span("toolbox.dispatch." + operation):
        raw = runtime_store._tool("dispatch_command")(
            operation=operation, payload=json.dumps(payload)
        )
    rows = json.loads(raw)
    if isinstance(rows, dict):
        rows = rows.get("rows", [rows])
    if not isinstance(rows, list) or len(rows) != 1:
        raise ValueError("Unexpected dispatch envelope")
    result = json.loads(rows[0]["result"])
    if not isinstance(result, dict):
        raise ValueError("Unexpected dispatch response")
    return result


def _enqueue(cfg: DispatchConfig, jobs: list[Work]) -> int:
    # A lost response is retried using the original durable job UUID. A task
    # name collision does not establish that the worker has completed.
    credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    deadline = time.monotonic() + 40
    duplicates = 0
    with AuthorizedSession(credentials) as session:
        for job in jobs:
            if time.monotonic() >= deadline:
                raise TimeoutError
            task = {
                "name": f"{cfg.queue}/tasks/{job.job_id}",
                "httpRequest": {
                    "httpMethod": "POST",
                    "url": f"{cfg.dispatch_worker_url}/internal/work",
                    "headers": queue_headers(),
                    "oidcToken": {
                        "serviceAccountEmail": cfg.tasks_invoker_sa_email,
                        "audience": cfg.dispatch_worker_url,
                    },
                    "body": base64.b64encode(job.model_dump_json().encode()).decode("ascii"),
                },
            }
            response = session.post(
                f"https://cloudtasks.googleapis.com/v2/{cfg.queue}/tasks",
                json={"task": task},
                timeout=5,
                allow_redirects=False,
            )
            if response.status_code == 409:
                try:
                    status = response.json().get("error", {}).get("status")
                except ValueError:
                    status = None
                if status == "ALREADY_EXISTS":
                    duplicates += 1
                    continue
                raise RuntimeError("Queue write unsuccessful")
            if response.status_code not in (200, 201):
                raise RuntimeError("Queue write unsuccessful")
    return duplicates


@app.post("/internal/scan")
async def scan(request: Request, body: Scan | None = None):
    cfg = await _authenticate(request, scan=True)
    started = time.monotonic()
    limit = (body or Scan()).limit
    try:
        result = await asyncio.wait_for(
            asyncio.to_thread(_command, "scan", {"limit": limit}), timeout=15
        )
        if not isinstance(result["jobs"], list) or len(result["jobs"]) > limit:
            raise ValueError("Scan exceeded batch")
        jobs = [Work.model_validate(j) for j in result["jobs"]]
        if len({j.job_id for j in jobs}) != len(jobs):
            raise ValueError("Duplicate dispatch")
        duplicates = 0
        if jobs:
            with runtime_span("dispatch.enqueue"):
                duplicates = await asyncio.wait_for(
                    asyncio.to_thread(_enqueue, cfg, jobs), timeout=50
                )
    except Exception:
        _LOG.warning(
            "Dispatch scan interrupted",
            extra={
                "workflow_operation": "scan.retry",
                "dispatch_status": "retry",
                "latency_ms": round((time.monotonic() - started) * 1000, 2),
            },
        )
        raise _retry() from None
    _LOG.info(
        "Dispatch scan complete",
        extra={
            "workflow_operation": "scan",
            "dispatch_status": "completed",
            "dispatch_enqueued": len(jobs) - duplicates,
            "dispatch_duplicates": duplicates,
            "latency_ms": round((time.monotonic() - started) * 1000, 2),
        },
    )
    return {"enqueued": len(jobs) - duplicates, "duplicates": duplicates}


@app.post("/internal/work")
async def work(request: Request, body: Work):
    await _authenticate(request, scan=False)
    started = time.monotonic()
    try:
        with runtime_span("dispatch.work", parent=request.headers.get("traceparent")):
            result = await asyncio.wait_for(
                asyncio.to_thread(_command, "work", body.model_dump(mode="json")), timeout=20
            )
        status = result["status"]
        if status not in _TERMINAL:
            raise ValueError("Retry required")
    except Exception:
        _LOG.warning(
            "Dispatch interrupted",
            extra={
                "workflow_operation": "work.retry",
                "dispatch_status": "retry",
                "latency_ms": round((time.monotonic() - started) * 1000, 2),
            },
        )
        raise _retry() from None
    _LOG.info(
        "Dispatch result",
        extra={
            "workflow_operation": f"work.{status}",
            "dispatch_status": status,
            "latency_ms": round((time.monotonic() - started) * 1000, 2),
        },
    )
    return {"status": status}
