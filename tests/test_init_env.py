from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest

from pacetrellis.config_values import model_pricing
from setup.init_env import (
    LOCAL_IDS,
    SECRET_KEYS,
    demo_env,
    initialize,
    rotate_secret,
    sync_missing,
)


def test_initializer_creates_one_complete_env_with_unique_secrets(tmp_path: Path):
    template = tmp_path / ".env.example"
    target = tmp_path / ".env"
    template.write_text(
        "GOOGLE_CLOUD_PROJECT=your-project-id\n"
        "IDENTITY_PLATFORM_PROJECT_ID=your-project-id\n"
        "ADMIN_DB_PASSWORD=change-me-admin-at-least-24-characters\n"
        "APP_DB_PASSWORD=change-me-application-at-least-24-characters\n"
        "ANALYTICS_DB_PASSWORD=change-me-analytics-at-least-24-characters\n"
        "PRIVACY_DB_PASSWORD=change-me-privacy-at-least-24-characters\n"
        "CDC_DB_PASSWORD=change-me-cdc-at-least-24-characters\n"
        "PSEUDONYMIZATION_KEY=change-me-pseudonymization-at-least-32-characters\n",
        encoding="utf-8",
    )

    initialize("cost-test-project", template=template, target=target)
    values = dict(
        line.split("=", 1)
        for line in target.read_text(encoding="utf-8").splitlines()
        if "=" in line
    )

    assert values["GOOGLE_CLOUD_PROJECT"] == "cost-test-project"
    assert values["IDENTITY_PLATFORM_PROJECT_ID"] == values["GOOGLE_CLOUD_PROJECT"]
    assert b"\r" not in target.read_bytes()
    secrets = [values[key] for key in SECRET_KEYS]
    assert len(set(secrets)) == len(SECRET_KEYS)
    assert all(len(value) >= 24 and "change-me" not in value for value in secrets)


def test_rotate_secret_changes_only_the_selected_secret(tmp_path: Path):
    target = tmp_path / ".env"
    target.write_text(
        "GOOGLE_CLOUD_PROJECT=test-project\n"
        "PRIVACY_DB_PASSWORD=old-private-value\n"
        "APP_DB_PASSWORD=unchanged-value\n",
        encoding="utf-8",
    )

    rotate_secret("PRIVACY_DB_PASSWORD", target=target)
    values = dict(
        line.split("=", 1)
        for line in target.read_text(encoding="utf-8").splitlines()
        if "=" in line
    )
    assert values["PRIVACY_DB_PASSWORD"] != "old-private-value"
    assert len(values["PRIVACY_DB_PASSWORD"]) >= 24
    assert values["APP_DB_PASSWORD"] == "unchanged-value"
    assert b"\r" not in target.read_bytes()


def test_sync_appends_new_settings_without_changing_existing_values(tmp_path: Path):
    template = tmp_path / ".env.example"
    target = tmp_path / ".env"
    template.write_text("EXISTING=new\nCDC_DB_PASSWORD=placeholder\n", encoding="utf-8")
    target.write_text("EXISTING=preserved\n", encoding="utf-8")
    sync_missing(template=template, target=target)
    values = dict(line.split("=", 1) for line in target.read_text().splitlines() if "=" in line)
    assert values["EXISTING"] == "preserved"
    assert len(values["CDC_DB_PASSWORD"]) >= 24


def test_sync_fills_only_missing_identity_project_and_writes_lf(tmp_path):
    template, target = tmp_path / ".env.example", tmp_path / ".env"
    template.write_bytes(b"IDENTITY_PLATFORM_PROJECT_ID=placeholder\r\n")
    target.write_bytes(b"GOOGLE_CLOUD_PROJECT=test-project\r\n")
    sync_missing(template=template, target=target)
    expected = b"GOOGLE_CLOUD_PROJECT=test-project\n\nIDENTITY_PLATFORM_PROJECT_ID=test-project\n"
    assert target.read_bytes() == expected
    sync_missing(template=template, target=target)
    assert target.read_bytes() == expected


@pytest.fixture
def demo(tmp_path):
    target = tmp_path / ".env"
    initialize("cost-test-project", target=target)
    return target


def _values(path):
    return dict(
        line.split("=", 1)
        for line in path.read_text().splitlines()
        if line and not line.startswith("#")
    )


def test_fresh_initialization_uses_new_secrets_and_four_dedicated_identities(demo):
    before = _values(demo)
    with pytest.raises(FileExistsError):
        initialize("cost-test-project", target=demo)
    assert _values(demo) == before
    initialize("cost-test-project", force=True, target=demo)
    fresh = _values(demo)
    assert all(fresh[key] != before[key] for key in SECRET_KEYS | LOCAL_IDS)
    assert len({UUID(fresh[key]) for key in LOCAL_IDS}) == 4
    assert all(UUID(fresh[key]).version == 4 for key in LOCAL_IDS)
    assert fresh["GOOGLE_CLOUD_PROJECT"] == fresh["IDENTITY_PLATFORM_PROJECT_ID"]
    assert demo_env(target=demo) == ["BOOTSTRAP_IDP_SUBJECT", "IDENTITY_BEFORE_CREATE_URL"]


def test_demo_model_price_and_database_defaults(demo):
    values = _values(demo)
    assert values["MODEL"] == "gemini-3.5-flash-lite"
    assert values["GOOGLE_CLOUD_LOCATION"] == "global"
    assert model_pricing(values) == (Decimal("0.30"), Decimal("2.50"), Decimal("0.01"))
    assert values["ENABLE_ALLOYDB_READ_POOL"] == "false"
    assert values["ANALYTICS_ALLOYDB_INSTANCE"] == values["ALLOYDB_INSTANCE"]
    assert values["EMBEDDING_MODEL"] == "gemini-embedding-2"
    assert values["EMBEDDING_DIMENSIONS"] == "3072"
    assert values["SEED_DEMO"] == "false"
    assert values["AUTO_SUSPEND_AFTER_DEPLOY"] == "true"
    assert values["ENABLE_BILLABLE_OPERATIONS"] == "false"
    assert values["BILLING_ACK"] == "NOT_ACKNOWLEDGED"


@pytest.mark.parametrize(
    "line",
    [
        "AUTH_MODE=disabled",
        "ENABLE_IDENTITY_CONTROLLED_REGISTRATION=false",
        "ENVIRONMENT=production",
        "COST_PROFILE=staging",
        "PROBE_MAX_READ_LATENCY_MS=5001",
        "PSEUDONYMIZATION_KEY=short",
        "APP_DB_PASSWORD=",
        "ENABLE_DATASTREAM=true",
        "CLOUD_OPERATION_ACTIVE=true",
        "ANALYTICS_BACKEND=native",
        "APP_DB_USER=$(echo leak)",
        "LOAD_TEST_SUBJECT_ID=invalid",
        "DEFAULT_TIMEZONE=",
        "ALLOYDB_ACTIVATION_POLICY=ALWAYS",
        "export BAD=sensitive",
        "APP_DB_PASSWORD=secret; echo unsafe",
        "RESOURCE_LABELS=environment=staging",
        "MODEL_TEMPERATURE=10",
        "EMBEDDING_MODEL=wrong-endpoint",
        "EMBEDDING_DIMENSIONS=768",
        "MODEL_INPUT_USD_PER_MILLION=",
        "MODEL_OUTPUT_USD_PER_MILLION=-1",
        "AGENT_MAX_COST_USD=0",
        "ENABLE_CONTEXT_EMBEDDINGS=1",
    ],
)
def test_invalid_or_ambiguous_demo_is_never_rewritten(demo, line):
    key = line.partition("=")[0]
    lines = [row for row in demo.read_text().splitlines() if not row.startswith(key + "=")]
    demo.write_text("\n".join([*lines, line]) + "\n")
    before = demo.read_bytes()
    with pytest.raises(ValueError) as exc:
        demo_env(target=demo)
    assert demo.read_bytes() == before
    assert "sensitive" not in str(exc.value)


def test_demo_duplicate_is_rejected_without_modifying_file(demo):
    original = demo.read_bytes()
    demo.write_bytes(original + b"APP_DB_PASSWORD=duplicate\n")
    before = demo.read_bytes()
    with pytest.raises(ValueError, match="Duplicate"):
        demo_env(target=demo)
    assert demo.read_bytes() == before


@pytest.mark.parametrize("key", ["DEFAULT_TENANT_ID", "DEMO_SUBJECT_ID", "LOAD_TEST_TENANT_ID"])
def test_demo_rejects_colliding_load_test_subject(demo, key):
    before = _values(demo)
    demo.write_text(demo.read_text().replace(before["LOAD_TEST_SUBJECT_ID"], before[key]))
    with pytest.raises(ValueError, match="LOAD_TEST_SUBJECT_ID"):
        demo_env(target=demo)


@pytest.mark.parametrize("key", ["GOOGLE_CLOUD_PROJECT", "APP_DB_PASSWORD", "PSEUDONYMIZATION_KEY"])
def test_demo_cli_reports_pending_names_without_disclosing_values(demo, monkeypatch, capsys, key):
    from setup import init_env

    check = init_env.demo_env
    monkeypatch.setattr(init_env, "demo_env", lambda **kwargs: check(target=demo, **kwargs))
    monkeypatch.setattr(sys, "argv", ["init_env", "--check-demo"])
    init_env.main()
    output = capsys.readouterr().out
    assert "Deployment blocked" in output and "BOOTSTRAP_IDP_SUBJECT" in output
    assert "IDENTITY_BEFORE_CREATE_URL" in output and _values(demo)[key] not in output
