from __future__ import annotations

import os
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from productivity_intelligence.config_values import MODEL_RATES, model_pricing
from setup.init_env import (
    LOCAL_IDS,
    RENAMED_SETTINGS,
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


@pytest.mark.parametrize("previous,current", RENAMED_SETTINGS.items())
def test_sync_never_replaces_renamed_values_with_defaults(tmp_path, previous, current):
    template, target = tmp_path / ".env.example", tmp_path / ".env"
    template.write_text(f"{current}=default\n", encoding="utf8")
    target.write_text(f"{previous}=operator-choice\n", encoding="utf8")
    before = target.read_bytes()
    with pytest.raises(ValueError, match=current):
        sync_missing(template=template, target=target)
    assert target.read_bytes() == before
    assert f"{current}=" in Path(".env.example").read_text(encoding="utf8")


def test_sync_preserves_explicit_replacement_if_legacy_key_remains(tmp_path):
    template, target = tmp_path / ".env.example", tmp_path / ".env"
    template.write_text("APP_DB_USER=default\n", encoding="utf8")
    target.write_text("ALLOYDB_USER=former\nAPP_DB_USER=current\n", encoding="utf8")
    before = target.read_bytes()
    sync_missing(template=template, target=target)
    assert target.read_bytes() == before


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


def test_migration_upgrades_only_retired_defaults_without_repricing_custom_models(demo):
    original = _values(demo)
    old = {**original, "MODEL": "gemini-2.5-flash", "MODEL_TEMPERATURE": "0.2"}
    old.update(dict.fromkeys(MODEL_RATES, ""))
    demo.write_text("".join(f"{k}={v}\n" for k, v in old.items()))
    demo_env(repair=True, target=demo)
    assert _values(demo) == original
    for repair in (False, True):
        custom = {**old, "MODEL": "custom-model", "AGENT_MAX_COST_USD": ""}
        demo.write_text("".join(f"{k}={v}\n" for k, v in custom.items() if k not in MODEL_RATES))
        if repair:
            demo_env(repair=True, target=demo)
        else:
            sync_missing(target=demo)
        assert _values(demo) == custom


def test_migration_requires_review_of_explicit_prices_on_retired_model(demo):
    demo.write_text(demo.read_text().replace("gemini-3.5-flash-lite", "gemini-2.5-flash"))
    before = demo.read_bytes()
    with pytest.raises(ValueError, match="token prices"):
        demo_env(repair=True, target=demo)
    assert demo.read_bytes() == before


def test_migrate_demo_preserves_operator_values_and_is_idempotent(demo, monkeypatch):
    from setup.load_inventory import fixture_plan
    from setup.validate_config import validate

    before = _values(demo)
    defaults = _values(Path(".env.example"))
    legacy = {
        **before,
        "BIGQUERY_MCP_URL": "https://unused.invalid",
        "PSEUDONYMIZATION_KEY": defaults["PSEUDONYMIZATION_KEY"],
        "RESOURCE_LABELS": "application=productivity-intelligence,environment=demo,"
        "managed-by=repository",
        "BIGQUERY_NATIVE_TABLE": "activity_events_native",
        "AUTO_SUSPEND_AFTER_DEPLOY": "true",
        "LOAD_TEST_TENANT_ID": before["DEFAULT_TENANT_ID"],
        "LOAD_TEST_SUBJECT_ID": before["DEMO_SUBJECT_ID"],
        "ASSISTANT_TIMEOUT_SECONDS": "309",
        "MONITORING_P95_LATENCY_MS": "7100",
        "ENABLE_BILLABLE_OPERATIONS": "true",
        "BILLING_ACK": "I_ACKNOWLEDGE_GCP_CHARGES",
        "DR_OPERATION_ACK": "stale",
        "CDC_START_ACK": "stale",
    }
    for old, new in RENAMED_SETTINGS.items():
        legacy[old] = legacy.pop(new)
    for key in ("PROBE_MAX_READ_LATENCY_MS", "AGENT_MAX_TOTAL_TOKENS", "ENABLE_WORKFLOW_DISPATCH"):
        del legacy[key]
    demo.write_text("# operator note\n" + "".join(f"{k}={v}\n" for k, v in legacy.items()))
    original = demo.read_bytes()
    with pytest.raises(ValueError, match="settings"):
        demo_env(target=demo)
    assert demo.read_bytes() == original
    waiting = ["BOOTSTRAP_IDP_SUBJECT", "IDENTITY_BEFORE_CREATE_URL"]
    assert demo_env(repair=True, target=demo) == waiting
    fixed = _values(demo)
    assert fixed.keys() == defaults.keys()
    assert fixed["ASSISTANT_TIMEOUT_SECONDS"] == "309"
    assert fixed["ENABLE_BILLABLE_OPERATIONS"] == "false"
    assert fixed["AUTO_SUSPEND_AFTER_DEPLOY"] == "true"
    assert fixed["ENABLE_IDENTITY_CONTROLLED_REGISTRATION"] == "true"
    assert fixed["AUTH_MODE"] == "identity_platform"
    assert all(v == "NOT_ACKNOWLEDGED" for k, v in fixed.items() if k.endswith("_ACK"))
    assert fixed["PROBE_MAX_READ_LATENCY_MS"] == "2000"
    assert fixed["MONITORING_P95_LATENCY_MS"] == "7100"
    for k in ("BIGQUERY_NATIVE_TABLE", "RESOURCE_LABELS", "AGENT_MAX_TOTAL_TOKENS"):
        assert fixed[k] == defaults[k]
    assert len(fixed["PSEUDONYMIZATION_KEY"]) >= 32
    assert fixed["PSEUDONYMIZATION_KEY"] != defaults["PSEUDONYMIZATION_KEY"]
    for k in SECRET_KEYS - {"PSEUDONYMIZATION_KEY"}:
        assert fixed[k] == before[k]
    for k, value in fixed.items():
        monkeypatch.setenv(k, value.strip('"'))
    # Repair preserves unresolved identity inputs. Provisioning must still stop.
    with pytest.raises(ValueError, match="BOOTSTRAP_IDP_SUBJECT"):
        validate()
    monkeypatch.setenv("BOOTSTRAP_IDP_SUBJECT", "synthetic-owner")
    with pytest.raises(ValueError, match="IDENTITY_BEFORE_CREATE_URL"):
        validate()
    monkeypatch.setenv("IDENTITY_BEFORE_CREATE_URL", "https://fixture.invalid/hook")
    validate()
    fixture_plan(
        str(uuid4()),
        fixed["LOAD_TEST_TENANT_ID"],
        fixed["LOAD_TEST_SUBJECT_ID"],
        date(2026, 1, 1),
        date(2026, 1, 2),
        int(fixed["LOAD_TEST_FIXTURE_EVENTS"]),
    )
    content = demo.read_bytes()
    assert b"# operator note\n" in content and b"\r" not in content
    assert demo_env(target=demo) == demo_env(repair=True, target=demo) == waiting
    assert content == demo.read_bytes()
    if os.name != "nt":
        assert demo.stat().st_mode & 0o777 == 0o600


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
        "ALLOYDB_USER=other",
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
        demo_env(repair=True, target=demo)
    assert demo.read_bytes() == before
    assert "sensitive" not in str(exc.value)


def test_demo_duplicate_and_failed_replace_leave_no_private_copy(demo, monkeypatch):
    original = demo.read_bytes()
    demo.write_bytes(original + b"APP_DB_PASSWORD=duplicate\n")
    with pytest.raises(ValueError, match="Duplicate"):
        demo_env(repair=True, target=demo)
    demo.write_bytes(original + b"BIGQUERY_MCP_URL=http://unused.invalid\n")
    before = demo.read_bytes()

    def refuse(*args):
        raise PermissionError

    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(PermissionError):
        demo_env(repair=True, target=demo)
    assert demo.read_bytes() == before
    assert list(demo.parent.iterdir()) == [demo]


def test_demo_preserves_existing_key_custom_table_and_private_identity(demo):
    source = demo.read_text().replace("replace-with-identity-platform-uid", "owner")
    source = source.replace(
        "IDENTITY_BEFORE_CREATE_URL=", "IDENTITY_BEFORE_CREATE_URL=https://example.invalid/hook"
    )
    source = source.replace("public_analytics_export_events", "custom_table")
    demo.write_text(source.replace("ENABLE_STRUCTURED_LOGGING=", "STRUCTURED_LOGGING="))
    before = _values(demo)
    assert demo_env(repair=True, target=demo) == []
    assert demo_env(target=demo) == []
    after = _values(demo)
    for key in before.keys() - {"STRUCTURED_LOGGING"}:
        assert before[key] == after[key]


@pytest.mark.parametrize("key", ["DEFAULT_TENANT_ID", "DEMO_SUBJECT_ID", "LOAD_TEST_TENANT_ID"])
def test_demo_reserves_other_owners_and_isolates_only_the_collision(demo, key):
    before = _values(demo)
    demo.write_text(demo.read_text().replace(before["LOAD_TEST_SUBJECT_ID"], before[key]))
    with pytest.raises(ValueError, match="LOAD_TEST_SUBJECT_ID"):
        demo_env(target=demo)
    demo_env(repair=True, target=demo)
    after = _values(demo)
    assert after["LOAD_TEST_SUBJECT_ID"] not in set(before.values())
    assert after["LOAD_TEST_TENANT_ID"] == before["LOAD_TEST_TENANT_ID"]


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
