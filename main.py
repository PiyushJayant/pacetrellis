import logging
import os
import sys

from fastapi import Request
from fastapi.responses import JSONResponse
from google.adk.cli.fast_api import get_fast_api_app

APP_ROOT = os.path.dirname(os.path.abspath(__file__))
PACKAGED_AGENTS_DIR = os.path.join(APP_ROOT, "agents")
AGENTS_DIR = os.environ.get(
    "AGENTS_DIR",
    PACKAGED_AGENTS_DIR if os.path.isdir(PACKAGED_AGENTS_DIR) else APP_ROOT,
)
if AGENTS_DIR not in sys.path:
    sys.path.insert(0, AGENTS_DIR)

from productivity_intelligence.config import settings  # noqa: E402
from productivity_intelligence.identity import identity_middleware  # noqa: E402
from productivity_intelligence.observability import (  # noqa: E402
    configure_logging,
    request_observability_middleware,
)

configure_logging()

# Force capability discovery during process startup. ADK otherwise imports an
# agent lazily on the first conversational request, making readiness vacuous.
from productivity_intelligence.action_api import creation_router  # noqa: E402
from productivity_intelligence.action_api import router as action_router  # noqa: E402
from productivity_intelligence.agent import root_agent as _root_agent  # noqa: E402,F401
from productivity_intelligence.auth_session_api import router as auth_session_router  # noqa: E402
from productivity_intelligence.booking_api import router as booking_router  # noqa: E402
from productivity_intelligence.chat_output import chat_output_middleware  # noqa: E402
from productivity_intelligence.console_api import router as console_router  # noqa: E402
from productivity_intelligence.context_api import router as context_router  # noqa: E402
from productivity_intelligence.learning_api import router as learning_router  # noqa: E402
from productivity_intelligence.memory_api import router as memory_router  # noqa: E402
from productivity_intelligence.privacy_api import router as privacy_router  # noqa: E402
from productivity_intelligence.review_api import router as review_router  # noqa: E402
from productivity_intelligence.runtime_store import register_services  # noqa: E402
from productivity_intelligence.skills_api import router as skills_router  # noqa: E402
from productivity_intelligence.status import capabilities  # noqa: E402
from productivity_intelligence.task_goals_api import router as task_goals_router  # noqa: E402
from productivity_intelligence.tenant_admin_api import router as tenant_admin_router  # noqa: E402
from productivity_intelligence.watch_api import router as watch_router  # noqa: E402
from productivity_intelligence.workflows_api import router as workflow_router  # noqa: E402

logger = logging.getLogger(__name__)

logger.info("Starting Productivity Intelligence Platform...")

storage_uri = register_services() if settings.auth_mode == "identity_platform" else None
app = get_fast_api_app(
    agents_dir=AGENTS_DIR,
    web=settings.auth_mode == "disabled",
    session_service_uri=storage_uri,
    artifact_service_uri=storage_uri,
    memory_service_uri=storage_uri,
    use_local_storage=storage_uri is None,
)
# Debug, evaluation, builder, and live-development transports are not production
# application APIs. Remove them entirely when end-user authentication is active.
if settings.auth_mode == "identity_platform":
    blocked_fragments = (
        "/debug/",
        "/dev/",
        "/builder/",
        "/eval",
        "/metrics-info",
        "/run_live",
    )
    app.router.routes = [
        route
        for route in app.router.routes
        if not any(
            fragment in getattr(route, "path", "")
            for fragment in blocked_fragments
        )
    ]
app.middleware("http")(chat_output_middleware)
app.middleware("http")(identity_middleware)
# Outermost so denied requests also have a correlation ID and latency.
app.middleware("http")(request_observability_middleware)
logger.info("ADK FastAPI app created successfully")
app.include_router(tenant_admin_router)
app.include_router(privacy_router)
if settings.auth_mode == "identity_platform" and settings.app_mode == "full":
    app.include_router(task_goals_router)
    app.include_router(workflow_router)
    app.include_router(memory_router)
    app.include_router(watch_router)
    app.include_router(skills_router)
    app.include_router(console_router)
    app.include_router(auth_session_router)
    app.include_router(learning_router)
    app.include_router(booking_router)
    app.include_router(context_router)
    app.include_router(review_router)
    app.include_router(action_router)
    app.include_router(creation_router)


@app.get("/healthz", include_in_schema=False)
def healthz():
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
def readyz():
    snapshot = capabilities.snapshot()
    return JSONResponse(snapshot, status_code=200 if snapshot["ready"] else 503)


@app.get("/auth/me", include_in_schema=False)
def auth_me(request: Request):
    identity = request.state.identity
    return {
        "tenant_id": str(identity.tenant_id),
        "subject_id": str(identity.subject_id),
        "role": identity.role,
    }

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))
