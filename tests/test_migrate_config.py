import json
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from migration_fixtures import LEGACY_BASELINES

from setup import migrate
from setup.migrate import quote_identifier
from setup.migration_runner import (
    LEGACY_MANIFEST_SHA256,
    REVIEWED_MANIFEST_SHA256,
    MigrationPlan,
    legacy_templates,
    migration_manifest_sha256,
)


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
    assert quote_identifier("pacetrellis") == '"pacetrellis"'

    for invalid in ("PaceTrellis", "pacetrellis-db", "postgres; DROP DATABASE postgres"):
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
        "EMBEDDING_MODEL": "gemini-embedding-2",
        "EMBEDDING_DIMENSIONS": "3072",
        "ANALYTICS_QUERY_TIMEOUT_SECONDS": "5",
        "AUTH_MODE": "disabled",
        "SEED_DEMO": "false",
        "DEMO_SUBJECT_ID": "22222222-2222-4222-8222-222222222222",
        "DEFAULT_TENANT_ID": "11111111-1111-4111-8111-111111111111",
    }
    monkeypatch.setattr(migrate, "required", lambda name: values.get(name, "fixture"))
    return values


def test_fresh_embedding_endpoint_covers_grant_reads_writes_and_seed():
    migrations = migrate.discover_migrations(Path("setup"))
    rendered = [migrate.bind_note_endpoint(m.sql) for m in migrations]
    sql = "\n".join(rendered).replace("__EMBEDDING_MODEL__", "gemini-embedding-2")
    assert "GRANT EXECUTE ON FUNCTION google_ml.text_embedding TO pacetrellis_app" in sql
    assert sql.count("google_ml.text_embedding('gemini-embedding-2',") == 2
    assert "google_ml.embedding(" not in sql
    assert "google_ml.text_embedding(" in Path("setup/seed_demo.sql").read_text(encoding="utf8")


def test_wrong_note_width_rejected_before_credentials(monkeypatch, migration_settings):
    original = migrate.required
    monkeypatch.setattr(
        migrate, "required", lambda key: "768" if key == "EMBEDDING_DIMENSIONS" else original(key)
    )
    connector = MagicMock()
    monkeypatch.setattr(migrate, "Connector", connector)
    with pytest.raises(ValueError, match="EMBEDDING_DIMENSIONS"):
        migrate.main()
    connector.assert_not_called()


def test_incompatible_note_table_stops_before_role_changes(monkeypatch, migration_settings):
    connector = MagicMock()
    cursor = connector.connect.return_value.cursor.return_value
    cursor.fetchone.return_value = [768]
    monkeypatch.setattr(migrate, "Connector", lambda: connector)
    monkeypatch.setattr(migrate, "plan_migrations", lambda *_: MigrationPlan((), (), (), "test"))
    with pytest.raises(RuntimeError, match="separate embedding migration"):
        migrate.main()
    assert not any("ROLE" in call.args[0] for call in cursor.execute.call_args_list)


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


@pytest.mark.parametrize("dimensions", [3072, 768, None], ids=["ok", "bad-vector", "unsafe-role"])
def test_only_emit_verified_evidence_after_postchecks(
    monkeypatch, tmp_path, capsys, dimensions, migration_settings
):
    evidence = tmp_path / "evidence.json"
    monkeypatch.setenv("MIGRATION_EVIDENCE_PATH", str(evidence))
    connector = MagicMock()
    connection = connector.connect.return_value
    cursor = connection.cursor.return_value
    # Inspect note dimensions, then four logins and the NOLOGIN group.
    cursor.fetchone.side_effect = [None] * 6 + ([None, [dimensions]] if dimensions else [[1]])
    monkeypatch.setattr(migrate, "Connector", lambda: connector)
    monkeypatch.setattr(migrate, "discover_migrations", lambda _: [])
    monkeypatch.setattr(migrate, "plan_migrations", lambda *_: MigrationPlan((), (), (), "test"))
    monkeypatch.setattr(migrate, "apply_migrations", lambda *_: [])
    if dimensions is None:
        with pytest.raises(RuntimeError, match="Unsafe database membership"):
            migrate.main()
        assert not evidence.exists()
        assert not any("ALTER ROLE" in call.args[0] for call in cursor.execute.call_args_list)
    elif dimensions == 3072:
        migrate.main()
        assert {c.args[0] for c in cursor.execute.call_args_list if "PASSWORD" in c.args[0]} == {
            f'ALTER ROLE "{role}" LOGIN PASSWORD \'fixture\''
            for role in ("app", "analytics", "privacy", "cdc")
        }
        result = json.loads(evidence.read_text(encoding="utf-8"))
        assert result["verified"] and result["postchecks_passed"]
    else:
        with pytest.raises(RuntimeError, match="Unexpected embedding dimension"):
            migrate.main()
        assert not evidence.exists()
        assert "verified" not in capsys.readouterr().out
        assert not any("PASSWORD" in c.args[0] for c in cursor.execute.call_args_list)
    assert "pg_advisory_lock" in cursor.execute.call_args_list[0].args[0]
    statements = [item.args[0] for item in cursor.execute.call_args_list]
    assert 'CREATE ROLE "pacetrellis_dispatch" NOLOGIN' in statements
    assert not any('ALTER ROLE "pacetrellis_dispatch"' in sql for sql in statements)
    connection.close.assert_called_once()
    connector.close.assert_called_once()


@pytest.mark.parametrize("new_login", [None, "app", "analytics", "privacy", "cdc"])
def test_only_new_logins_receive_credentials(monkeypatch, migration_settings, new_login):
    connector = MagicMock()
    cursor = connector.connect.return_value.cursor.return_value
    roles = ("app", "analytics", "privacy", "cdc", "pacetrellis_dispatch")
    existing = [None if role == new_login else [1] for role in roles]
    cursor.fetchone.side_effect = [None, *existing, None, [3072]]
    monkeypatch.setattr(migrate, "Connector", lambda: connector)
    monkeypatch.setattr(migrate, "discover_migrations", lambda _: [])
    monkeypatch.setattr(migrate, "plan_migrations", lambda *_: MigrationPlan((), (), (), "test"))
    monkeypatch.setattr(migrate, "apply_migrations", lambda *_: [])
    migrate.main()
    changes = [call.args[0] for call in cursor.execute.call_args_list
               if "LOGIN" in call.args[0] or "PASSWORD" in call.args[0]]
    assert changes == ([
        f'CREATE ROLE "{new_login}" NOLOGIN',
        f'ALTER ROLE "{new_login}" LOGIN PASSWORD \'fixture\'',
    ] if new_login else [])


def test_overlapping_database_logins_stop_before_connection(monkeypatch, migration_settings):
    migration_settings["CDC_DB_USER"] = migration_settings["APP_DB_USER"]
    connector = MagicMock()
    monkeypatch.setattr(migrate, "Connector", connector)
    with pytest.raises(ValueError, match="distinct"):
        migrate.main()
    connector.assert_not_called()


@pytest.mark.parametrize(
    "setting",
    ["ADMIN_DB_USER", "APP_DB_USER", "ANALYTICS_DB_USER", "PRIVACY_DB_USER", "CDC_DB_USER"],
)
@pytest.mark.parametrize("group", ["pacetrellis_dispatch", "productivity_dispatch"])
def test_dispatch_group_is_reserved_and_cannot_become_a_login(monkeypatch, setting, group):
    monkeypatch.setattr(
        migrate, "required", lambda key: group if key == setting else "test"
    )
    connector = MagicMock()
    monkeypatch.setattr(migrate, "Connector", connector)
    with pytest.raises(ValueError, match="dispatch group"):
        migrate.main()
    connector.assert_not_called()


def test_legacy_database_blocks_default_database_creation(monkeypatch, migration_settings):
    migration_settings["ALLOYDB_DATABASE"] = "pacetrellis"
    connector = MagicMock()
    cursor = connector.connect.return_value.cursor.return_value
    cursor.fetchone.side_effect = [None, [1]]
    monkeypatch.setattr(migrate, "Connector", lambda: connector)
    with pytest.raises(RuntimeError, match="Legacy database found"):
        migrate.main()
    assert not any("CREATE DATABASE" in c.args[0] for c in cursor.execute.call_args_list)


@contextmanager
def migration_job(monkeypatch, migration_settings, *, legacy=False):
    """Exercise the full job and real grants, with only AlloyDB and its vector type simulated."""
    from test_release_postgres import operational_database, postgres_baseline

    with operational_database(through=0, legacy=legacy) as database:
        database.autocommit = True
        admin = database.cursor()
        admin.execute("CREATE FUNCTION vector_dims(text) RETURNS int AS $$ SELECT 3072 $$ "
                      "LANGUAGE sql")
        admin.execute("SET fixture.note_width = '3072'")
        prefix = "productivity" if legacy else "pacetrellis"
        for role in ("app", "analytics", "privacy", "cdc"):
            migration_settings[f"{role.upper()}_DB_USER"] = f"{prefix}_{role}"
        migration_settings["SEED_DEMO"] = "true"
        raw = database.cursor()
        statements = []

        def execute(sql, *args):
            statements.append(sql)
            # The local vector domain has no typmod. Supply the simulated width
            # while reading the real type, provenance and definitions from PostgreSQL.
            sql = postgres_baseline(sql).replace(
                "a.atttypmod", "current_setting('fixture.note_width')::int"
            )
            raw.execute(sql, *args)

        connector = MagicMock()
        cursor = MagicMock(wraps=raw)
        cursor.execute.side_effect = execute
        connector.connect.return_value.cursor.return_value = cursor
        monkeypatch.setattr(migrate, "Connector", lambda: connector)
        yield admin, statements


@pytest.fixture
def populated_install(monkeypatch, migration_settings):
    with migration_job(monkeypatch, migration_settings) as (admin, statements):
        migrate.main()
        admin.execute("SELECT count(*) FROM notes WHERE embedding IS NOT NULL")
        assert admin.fetchone()[0] == 1
        admin.execute("SELECT count(*) FROM schema_migrations WHERE version LIKE '0038_%'")
        assert admin.fetchone()[0] == 1
        migration_settings["SEED_DEMO"] = "false"
        statements.clear()
        yield admin, statements


@pytest.mark.postgres
def test_replay_keeps_passwords_login_states_and_grants(populated_install, migration_settings):
    admin, statements = populated_install

    def snapshot():
        admin.execute("SELECT rolname, rolcanlogin, rolpassword FROM pg_authid "
                      "WHERE rolname LIKE 'pacetrellis_%' ORDER BY rolname")
        roles = admin.fetchall()
        admin.execute("SELECT oid, proacl::text FROM pg_proc WHERE pronamespace IN "
                      "('public'::regnamespace, 'google_ml'::regnamespace) ORDER BY oid")
        grants = admin.fetchall()
        admin.execute("SELECT oid, relacl::text FROM pg_class "
                      "WHERE relnamespace = 'public'::regnamespace ORDER BY oid")
        return roles, grants, admin.fetchall()

    for role in ("app", "analytics", "privacy", "cdc"):
        admin.execute(f"ALTER ROLE pacetrellis_{role} LOGIN PASSWORD 'synthetic-{role}'")
        migration_settings[f"{role.upper()}_DB_PASSWORD"] = "different-secret-version"
    for role in ("app", "analytics", "privacy", "cdc"):
        admin.execute(f"ALTER ROLE pacetrellis_{role} NOLOGIN")
        before = snapshot()
        migrate.main()
        assert snapshot() == before
        admin.execute(f"ALTER ROLE pacetrellis_{role} LOGIN")
    assert not any("PASSWORD" in sql or "LOGIN" in sql for sql in statements)


@pytest.mark.postgres
def test_incompatible_populated_install_stops_before_role_changes(populated_install):
    admin, statements = populated_install
    incompatible = [
        "SET fixture.note_width = '768'",
        "COMMENT ON COLUMN notes.embedding IS NULL",
        "COMMENT ON COLUMN notes.embedding IS 'pacetrellis:google_ml.text_embedding:legacy:3072'",
        "REVOKE EXECUTE ON FUNCTION google_ml.text_embedding FROM pacetrellis_app",
        "GRANT EXECUTE ON FUNCTION google_ml.text_embedding TO pacetrellis_app WITH GRANT OPTION",
        "CREATE FUNCTION google_ml.embedding(text,text) RETURNS text LANGUAGE sql "
        "AS $$ SELECT 'legacy' $$; "
        "GRANT EXECUTE ON FUNCTION google_ml.embedding TO pacetrellis_app",
        "REVOKE USAGE ON SCHEMA google_ml FROM pacetrellis_app",
        "GRANT EXECUTE ON FUNCTION create_one TO pacetrellis_app",
        "GRANT EXECUTE ON FUNCTION context_command TO PUBLIC",
        "REVOKE EXECUTE ON FUNCTION create_command FROM pacetrellis_app",
    ]
    for name, old, new in (
        ("context_command", "gemini-embedding-2", "legacy-model"),
        ("create_one", "google_ml.text_embedding", "google_ml.embedding"),
        ("create_command", "RETURN create_one", "RETURN public.create_one"),
    ):
        admin.execute("SELECT pg_get_functiondef(%s::regproc)", (f"public.{name}",))
        definition = admin.fetchone()[0]
        assert old in definition
        incompatible.append(definition.replace(old, new))
    for change in incompatible:
        statements.clear()
        admin.execute("BEGIN")
        try:
            admin.execute(change)
            with pytest.raises(RuntimeError, match="Existing note"):
                migrate.main()
            assert not any("CREATE ROLE" in sql or "ALTER ROLE" in sql for sql in statements)
            assert not any("health check" in sql for sql in statements)
        finally:
            admin.execute("ROLLBACK")


@pytest.mark.postgres
@pytest.mark.parametrize("count,manifest", LEGACY_BASELINES)
def test_archived_upgrade_keeps_legacy_clients_and_roles(
    monkeypatch, migration_settings, tmp_path, count, manifest
):
    from test_release_postgres import postgres_baseline, render

    evidence = tmp_path / "upgrade.json"
    monkeypatch.setenv("MIGRATION_EVIDENCE_PATH", str(evidence))
    with migration_job(monkeypatch, migration_settings, legacy=True) as (admin, statements):
        def rows(sql):
            admin.execute(sql)
            return admin.fetchall()

        archive = legacy_templates(migrate.discover_migrations(Path("setup")))
        assert migration_manifest_sha256(archive[:count]) == manifest
        baseline = []
        for item in archive[:count]:
            sql = render(item.sql).replace("test-model", "gemini-embedding-2")
            if item.version == "0001_baseline":
                sql = postgres_baseline(sql)
                sql += (
                    "\nCOMMENT ON COLUMN public.notes.embedding IS "
                    "'productivity:google_ml.text_embedding:gemini-embedding-2:3072';"
                )
            baseline.append(replace(item, sql=sql))
        migrate.apply_migrations(admin, baseline)
        admin.execute(render(Path("setup/seed_demo.sql").read_text(encoding="utf-8")))
        migration_settings["SEED_DEMO"] = "false"
        subjects = rows("SELECT id, issuer, external_subject FROM subjects ORDER BY id")
        notes = rows("SELECT id, content, embedding FROM notes ORDER BY id")
        assert subjects and notes
        history = "SELECT version, checksum, applied_at FROM schema_migrations ORDER BY version"
        before = rows(history)
        admin.execute("SET ROLE productivity_app")
        admin.execute("PREPARE old_client AS SELECT id, content FROM notes ORDER BY id")
        client = rows("EXECUTE old_client")
        admin.execute("RESET ROLE")

        migration_settings["ANALYTICS_DB_USER"] = "wrong_analytics"
        with pytest.raises(RuntimeError, match="Legacy database role binding mismatch"):
            migrate.main()
        assert rows(history) == before and not evidence.exists()
        assert not any("CREATE ROLE" in sql or "ALTER ROLE" in sql for sql in statements)
        migration_settings["ANALYTICS_DB_USER"] = "productivity_analytics"

        migrate.main()
        result = json.loads(evidence.read_bytes())
        assert result["lineage"] == "6e1d550" and result["dispatch_role"] == "productivity_dispatch"
        assert result["manifest_sha256"] == REVIEWED_MANIFEST_SHA256
        assert result["installed_manifest_sha256"] == LEGACY_MANIFEST_SHA256
        assert result["newly_applied_versions"] == [item.version for item in archive[count:]]
        assert rows("SELECT id, issuer, external_subject FROM subjects ORDER BY id") == subjects
        assert rows("SELECT id, content, embedding FROM notes ORDER BY id") == notes
        after = rows(history)
        assert all(row in after for row in before)
        admin.execute("SET ROLE productivity_app")
        assert rows("EXECUTE old_client") == client
        assert rows("SELECT classify_productivity_topic('learn')")[0][0] == "learning"
        admin.execute("RESET ROLE")
        admin.execute("SET ROLE productivity_analytics")
        assert rows("SELECT count(*) FROM productivity_topics")[0][0] > 0
        assert rows("SELECT count(*) FROM activity_events")[0][0] >= 0
        admin.execute("RESET ROLE")
        assert rows(
            "SELECT has_function_privilege('productivity_dispatch', "
            "'dispatch_command(text,jsonb)', 'EXECUTE')"
        )[0][0]
        assert not rows(
            "SELECT has_function_privilege('productivity_app', "
            "'dispatch_command(text,jsonb)', 'EXECUTE')"
        )[0][0]
        migrate.main()
        assert json.loads(evidence.read_bytes())["newly_applied_versions"] == []
        assert rows(history) == after
        assert not any("CREATE ROLE" in sql or "PASSWORD" in sql for sql in statements)
