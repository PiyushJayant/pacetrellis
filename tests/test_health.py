import runpy
from dataclasses import replace
from uuid import uuid4

from fastapi.testclient import TestClient

import main
from productivity_intelligence import booking_api, config, console_api, identity, observability
from productivity_intelligence.status import capabilities


def test_authenticated_boot_protects_console_and_booking_routes(monkeypatch):
    settings = replace(config.settings, auth_mode="identity_platform", app_mode="full")
    for module in (config, identity, booking_api, console_api):
        monkeypatch.setattr(module, "settings", settings)
    monkeypatch.setattr(observability, "configure_logging", lambda: None)
    actor = identity.RequestIdentity(uuid4(), uuid4(), "viewer", "test", "member")
    monkeypatch.setattr(identity._verifier, "verify", lambda _: actor)
    monkeypatch.setattr(identity.membership_store, "authorize", lambda **_: "viewer")
    client = TestClient(runpy.run_path("main.py")["app"])
    assert client.get("/console").status_code == 200
    for endpoint in ("/api/bookings", "/api/console/tasks", "/api/console/overview"):
        assert client.get(endpoint).status_code == 401
        response = client.get(endpoint, headers={"Authorization": "Bearer test"})
        assert response.status_code == 403 and response.headers["Cache-Control"] == "no-store"


def test_health_endpoint_contains_no_dependency_details():
    response = TestClient(main.app).get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readiness_returns_503_for_missing_agents():
    capabilities.configure({"required_test_agent"})
    capabilities.mark_unavailable("required_test_agent", "dependency unavailable")
    response = TestClient(main.app).get("/readyz")
    assert response.status_code == 503
    assert response.json()["missing_agents"] == ["required_test_agent"]


def test_hosted_health_fallback_is_public_but_other_adk_routes_require_auth(monkeypatch):
    monkeypatch.setattr(
        identity, "settings", replace(identity.settings, auth_mode="identity_platform")
    )
    client = TestClient(main.app)
    for path in ("/health", "/healthz"):
        response = client.get(path)
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}
    assert client.get("/version").status_code == 401
    assert client.post("/health").status_code == 401
