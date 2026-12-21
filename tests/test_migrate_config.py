import json
from unittest.mock import MagicMock

import pytest

from setup import migrate
from setup.migrate import quote_identifier
from setup.migration_runner import MigrationPlan


def test_database_identifier_is_strictly_validated():
    assert quote_identifier("productivity_platform") == '"productivity_platform"'

    for invalid in ("Productivity", "productivity-platform", "postgres; DROP DATABASE postgres"):
        with pytest.raises(ValueError, match="ALLOYDB_DATABASE"):
            quote_identifier(invalid)


@pytest.mark.parametrize("dimensions", [768, 512])
def test_only_emit_verified_evidence_after_postchecks(monkeypatch, tmp_path, capsys, dimensions):
    evidence = tmp_path / "evidence.json"
    monkeypatch.setenv("MIGRATION_EVIDENCE_PATH", str(evidence))
    values = {
        "ALLOYDB_DATABASE": "postgres",
        "ALLOYDB_USER": "app",
        "ANALYTICS_DB_USER": "analytics",
        "PRIVACY_DB_USER": "privacy",
        "CDC_DB_USER": "cdc",
        "EMBEDDING_DIMENSIONS": "768",
        "ANALYTICS_QUERY_TIMEOUT_SECONDS": "5",
        "AUTH_MODE": "disabled",
        "DEMO_SUBJECT_ID": "22222222-2222-4222-8222-222222222222",
        "DEFAULT_TENANT_ID": "11111111-1111-4111-8111-111111111111",
    }
    monkeypatch.setattr(migrate, "required", lambda name: values.get(name, "fixture"))
    connector = MagicMock()
    connection = connector.connect.return_value
    cursor = connection.cursor.return_value
    cursor.fetchone.return_value = [dimensions]
    monkeypatch.setattr(migrate, "Connector", lambda: connector)
    monkeypatch.setattr(migrate, "discover_migrations", lambda _: [])
    monkeypatch.setattr(migrate, "plan_migrations", lambda *_: MigrationPlan((), (), (), "test"))
    monkeypatch.setattr(migrate, "apply_migrations", lambda *_: [])
    if dimensions == 768:
        migrate.main()
        result = json.loads(evidence.read_text(encoding="utf-8"))
        assert result["verified"] and result["postchecks_passed"]
    else:
        with pytest.raises(RuntimeError, match="Unexpected embedding dimension"):
            migrate.main()
        assert not evidence.exists()
        assert "verified" not in capsys.readouterr().out
    assert "pg_advisory_lock" in cursor.execute.call_args_list[0].args[0]
    connection.close.assert_called_once()
    connector.close.assert_called_once()
