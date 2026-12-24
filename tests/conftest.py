from __future__ import annotations

import os
from contextlib import ExitStack
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

# Tests set their own configuration. Developer credentials and cloud defaults
# in a local dotenv file must never affect collection or mocked providers.
os.environ["PYTHON_DOTENV_DISABLED"] = "1"

TEST_ENV = {
    "APP_MODE": "full",
    "MODEL": "gemini-3.5-flash-lite",
    "EMBEDDING_MODEL": "gemini-embedding-2",
    "EMBEDDING_DIMENSIONS": "3072",
    "GOOGLE_CLOUD_PROJECT": "test-project",
    "REGION": "us-central1",
    "TOOLBOX_URL": "http://127.0.0.1:5000",
    "TOOLBOX_AUDIENCE": "http://127.0.0.1:5000",
    "BIGQUERY_DATASET": "productivity_analytics",
    "BIGQUERY_ANALYTICS_PROCEDURE": "get_productivity_trends_v2",
    "ANALYTICS_BACKEND": "federated",
    "BIGQUERY_NATIVE_TVF": "productivity_trends_v3",
    "ANALYTICS_RETRY_ATTEMPTS": "3",
    "ANALYTICS_RETRY_BASE_SECONDS": "0",
    "ANALYTICS_RETRY_MAX_SECONDS": "0",
    "PSEUDONYMIZATION_KEY": "test-only-pseudonymization-key-00000000",
    "PRIVACY_RETENTION_DAYS": "90",
    "ROUTER_MAX_OUTPUT_TOKENS": "512",
    "ROUTER_THINKING_BUDGET": "0",
    "SPECIALIST_MAX_OUTPUT_TOKENS": "768",
    "SPECIALIST_THINKING_BUDGET": "0",
    "ANALYTICS_MAX_OUTPUT_TOKENS": "1024",
    "ANALYTICS_THINKING_BUDGET": "256",
    "ANALYTICS_MAX_RANGE_DAYS": "730",
    "ANALYTICS_QUERY_TIMEOUT_SECONDS": "30",
    "ANALYTICS_MAX_BYTES_BILLED": "1073741824",
    "AGENT_CONTEXT_MAX_EVENTS": "16",
    "MODEL_TEMPERATURE": "1.0",
    "DEFAULT_TIMEZONE": "Asia/Kolkata",
    "DEFAULT_PAGE_SIZE": "20",
    "LOG_LEVEL": "INFO",
    "ENABLE_STRUCTURED_LOGGING": "true",
    "ENABLE_REQUEST_LOGGING": "true",
    "REQUEST_ID_HEADER": "X-Request-ID",
    "AUTH_MODE": "disabled",
    "IDENTITY_PLATFORM_PROJECT_ID": "test-project",
    "IDENTITY_PLATFORM_TENANT_ID": "",
    "IDENTITY_TENANT_CLAIM": "app_tenant_id",
    "IDENTITY_ROLE_CLAIM": "app_role",
    "DEFAULT_TENANT_ID": "11111111-1111-4111-8111-111111111111",
    "DEMO_SUBJECT_ID": "22222222-2222-4222-8222-222222222222",
    "AUTH_CLOCK_SKEW_SECONDS": "30",
}

for key, value in TEST_ENV.items():
    os.environ.setdefault(key, value)


def pytest_collection_modifyitems(items):
    """Keep database selection explicit for dedicated modules and mixed suites."""
    for item in items:
        postgres = item.get_closest_marker("postgres") is not None
        dedicated = item.path.name.endswith("_postgres.py")
        if not postgres and (dedicated or "db" in getattr(item, "fixturenames", ())):
            raise pytest.UsageError(f"Missing postgres marker on {item.nodeid}")
        if postgres and not os.getenv("TEST_POSTGRES_HOST"):
            item.add_marker(pytest.mark.skip(reason="requires disposable PostgreSQL"))


@pytest.fixture
def approved_operation(monkeypatch):
    """Stub only the independent record when testing downstream behavior."""
    from setup import cloud_guard

    monkeypatch.setattr(cloud_guard, "verify_operation", lambda action: None)


@pytest.fixture
def db():
    """Use an isolated, migrated database for each PostgreSQL test."""
    from test_release_postgres import operational_database

    with operational_database() as connection:
        yield connection


@pytest.fixture
def identity_client():
    """Make clients for a caller's role without authenticating against a provider."""
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient

    from productivity_intelligence.identity import RequestIdentity

    def build(router, *, tenant_id, subject_id, role):
        app = FastAPI()

        @app.middleware("http")
        async def install_identity(request: Request, call_next):
            request.state.identity = RequestIdentity(
                tenant_id=tenant_id, subject_id=subject_id, external_subject="actor",
                issuer="https://securetoken.google.com/test-project", role=role,
            )
            return await call_next(request)

        app.include_router(router)
        return clients.enter_context(TestClient(app))

    with ExitStack() as clients:
        yield build


@pytest.fixture
def command_service(monkeypatch):
    """Bind a command router to a scoped identity and a test-local async store."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from productivity_intelligence.identity import identity_scope

    def build(api, actor, *, response):
        app = FastAPI()
        app.include_router(api.router)
        store = AsyncMock(return_value=response)
        monkeypatch.setattr(api, "execute", store)
        settings = replace(api.settings, app_mode="full", auth_mode="identity_platform")
        monkeypatch.setattr(api, "settings", settings)
        stack.enter_context(identity_scope(actor))
        return stack.enter_context(TestClient(app)), store

    with ExitStack() as stack:
        yield build
