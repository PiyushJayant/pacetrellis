from __future__ import annotations

from pathlib import Path

import pytest

from setup.init_env import RENAMED_SETTINGS, SECRET_KEYS, initialize, rotate_secret, sync_missing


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
