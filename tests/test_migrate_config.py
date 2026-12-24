import json
from unittest.mock import MagicMock

import pytest

from setup import migrate
from setup.migrate import quote_identifier
from setup.migration_runner import MigrationPlan


@pytest.fixture(autouse=True)
def approved_migration_job(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "test-project")
    monkeypatch.setenv("CLOUD_RUN_JOB", "migrate")
    monkeypatch.setenv("CLOUD_RUN_EXECUTION", "migrate-abcde")
    monkeypatch.setenv("APPROVED_JOB_SCOPE", "test-project/migrate/migrate")
    monkeypatch.setenv(
        "ALLOYDB_INSTANCE_URI",
        "projects/test-project/locations/us-central1/clusters/example/instances/primary",
    )


def test_database_identifier_is_strictly_validated():
    assert quote_identifier("productivity_platform") == '"productivity_platform"'

    for invalid in ("Productivity", "productivity-platform", "postgres; DROP DATABASE postgres"):
        with pytest.raises(ValueError, match="ALLOYDB_DATABASE"):
            quote_identifier(invalid)


def test_invalid_templates_stop_before_database_bootstrap(monkeypatch):
    discovery = MagicMock(side_effect=ValueError("damaged templates"))
    connector = MagicMock()
    monkeypatch.setattr(migrate, "discover_migrations", discovery)
    monkeypatch.setattr(migrate, "Connector", connector)
    with pytest.raises(ValueError, match="damaged templates"):
        migrate.main()
    connector.assert_not_called()


@pytest.fixture
def migration_settings(monkeypatch):
    values = {
        "ALLOYDB_DATABASE": "postgres",
        "APP_DB_USER": "app",
        "ANALYTICS_DB_USER": "analytics",
        "PRIVACY_DB_USER": "privacy",
        "CDC_DB_USER": "cdc",
        "EMBEDDING_DIMENSIONS": "768",
        "ANALYTICS_QUERY_TIMEOUT_SECONDS": "5",
        "AUTH_MODE": "disabled",
        "SEED_DEMO": "false",
        "DEMO_SUBJECT_ID": "22222222-2222-4222-8222-222222222222",
        "DEFAULT_TENANT_ID": "11111111-1111-4111-8111-111111111111",
    }
    monkeypatch.setattr(migrate, "required", lambda name: values.get(name, "fixture"))


def test_invalid_history_stops_before_role_bootstrap(monkeypatch, migration_settings):
    connector = MagicMock()
    connection = connector.connect.return_value
    cursor = connection.cursor.return_value
    cursor.fetchone.return_value = None
    cursor.fetchall.return_value = [("9999_unexpected", "0" * 64)]
    monkeypatch.setattr(migrate, "Connector", lambda: connector)
    with pytest.raises(RuntimeError, match="newer than this image"):
        migrate.main()
    statements = [call.args[0] for call in cursor.execute.call_args_list]
    assert "pg_advisory_lock" in statements[0]
    assert not any("CREATE ROLE" in sql or "ALTER ROLE" in sql for sql in statements)
    connection.close.assert_called_once()
    connector.close.assert_called_once()


@pytest.mark.parametrize("dimensions", [768, 512, None], ids=["ok", "bad-vector", "unsafe-role"])
def test_only_emit_verified_evidence_after_postchecks(
    monkeypatch, tmp_path, capsys, dimensions, migration_settings
):
    evidence = tmp_path / "evidence.json"
    monkeypatch.setenv("MIGRATION_EVIDENCE_PATH", str(evidence))
    connector = MagicMock()
    connection = connector.connect.return_value
    cursor = connection.cursor.return_value
    # Four application roles and a NOLOGIN group precede the privilege check.
    cursor.fetchone.side_effect = [None] * 5 + ([None, [dimensions]] if dimensions else [[1]])
    monkeypatch.setattr(migrate, "Connector", lambda: connector)
    monkeypatch.setattr(migrate, "discover_migrations", lambda _: [])
    monkeypatch.setattr(migrate, "plan_migrations", lambda *_: MigrationPlan((), (), (), "test"))
    monkeypatch.setattr(migrate, "apply_migrations", lambda *_: [])
    if dimensions is None:
        with pytest.raises(RuntimeError, match="Unsafe database membership"):
            migrate.main()
        assert not evidence.exists()
        assert not any("ALTER ROLE" in call.args[0] for call in cursor.execute.call_args_list)
    elif dimensions == 768:
        migrate.main()
        assert any(
            'ALTER ROLE "analytics" LOGIN PASSWORD' in call.args[0]
            for call in cursor.execute.call_args_list
        )
        result = json.loads(evidence.read_text(encoding="utf-8"))
        assert result["verified"] and result["postchecks_passed"]
    else:
        with pytest.raises(RuntimeError, match="Unexpected embedding dimension"):
            migrate.main()
        assert not evidence.exists()
        assert "verified" not in capsys.readouterr().out
    assert "pg_advisory_lock" in cursor.execute.call_args_list[0].args[0]
    statements = [item.args[0] for item in cursor.execute.call_args_list]
    assert 'CREATE ROLE "productivity_dispatch" NOLOGIN' in statements
    assert not any('ALTER ROLE "productivity_dispatch"' in sql for sql in statements)
    connection.close.assert_called_once()
    connector.close.assert_called_once()


def test_upgrade_preserves_existing_reporting_credential(monkeypatch, migration_settings):
    connector = MagicMock()
    cursor = connector.connect.return_value.cursor.return_value
    cursor.fetchone.side_effect = [[1]] * 5 + [None, [768]]
    monkeypatch.setattr(migrate, "Connector", lambda: connector)
    monkeypatch.setattr(migrate, "discover_migrations", lambda _: [])
    monkeypatch.setattr(migrate, "plan_migrations", lambda *_: MigrationPlan((), (), (), "test"))
    monkeypatch.setattr(migrate, "apply_migrations", lambda *_: [])
    migrate.main()
    reporting_changes = [
        call.args[0] for call in cursor.execute.call_args_list if '"analytics"' in call.args[0]
    ]
    assert reporting_changes
    assert all("PASSWORD" not in sql and "LOGIN" not in sql for sql in reporting_changes)


@pytest.mark.parametrize(
    "setting",
    ["ADMIN_DB_USER", "APP_DB_USER", "ANALYTICS_DB_USER", "PRIVACY_DB_USER", "CDC_DB_USER"],
)
def test_dispatch_group_is_reserved_and_cannot_become_a_login(monkeypatch, setting):
    monkeypatch.setattr(
        migrate, "required", lambda key: "productivity_dispatch" if key == setting else "test"
    )
    connector = MagicMock()
    monkeypatch.setattr(migrate, "Connector", connector)
    with pytest.raises(ValueError, match="dispatch group"):
        migrate.main()
    connector.assert_not_called()
