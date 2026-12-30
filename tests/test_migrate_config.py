import json
from contextlib import contextmanager
from pathlib import Path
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
    cursor.fetchall.return_value = []
    cursor.fetchone.side_effect = [None, None, [dimensions]] if dimensions else [None, [1]]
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
    cursor.fetchall.return_value = [
        (role, role != "pacetrellis_dispatch") for role in roles if role != new_login
    ]
    cursor.fetchone.side_effect = [None, None, [3072]]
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


def test_disabled_login_stops_before_creating_missing_roles(monkeypatch, migration_settings):
    connector = MagicMock()
    cursor = connector.connect.return_value.cursor.return_value
    cursor.fetchone.return_value = None
    cursor.fetchall.return_value = [("cdc", False)]
    monkeypatch.setattr(migrate, "Connector", lambda: connector)
    monkeypatch.setattr(migrate, "plan_migrations", lambda *_: MigrationPlan((), (), (), "test"))
    with pytest.raises(RuntimeError, match="cdc has NOLOGIN"):
        migrate.main()
    assert not any("ROLE" in call.args[0] for call in cursor.execute.call_args_list)


@pytest.mark.parametrize(
    "setting",
    ["ADMIN_DB_USER", "APP_DB_USER", "ANALYTICS_DB_USER", "PRIVACY_DB_USER", "CDC_DB_USER"],
)
def test_dispatch_group_is_reserved_and_cannot_become_a_login(monkeypatch, setting):
    monkeypatch.setattr(
        migrate, "required", lambda key: "pacetrellis_dispatch" if key == setting else "test"
    )
    connector = MagicMock()
    monkeypatch.setattr(migrate, "Connector", connector)
    with pytest.raises(ValueError, match="dispatch group"):
        migrate.main()
    connector.assert_not_called()


@contextmanager
def migration_job(monkeypatch, migration_settings):
    """Exercise the full job and real grants, with only AlloyDB and its vector type simulated."""
    from test_release_postgres import operational_database, postgres_baseline

    with operational_database(through=0) as database:
        database.autocommit = True
        admin = database.cursor()
        admin.execute("CREATE FUNCTION vector_dims(text) RETURNS int AS $$ SELECT 3072 $$ "
                      "LANGUAGE sql")
        admin.execute("SET fixture.note_width = '3072'")
        for role in ("app", "analytics", "privacy", "cdc"):
            migration_settings[f"{role.upper()}_DB_USER"] = f"pacetrellis_{role}"
            # Let the migration job bootstrap the fixture's four service logins.
            admin.execute(f"DROP ROLE pacetrellis_{role}")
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
    before = snapshot()
    migrate.main()
    assert snapshot() == before
    for role in ("app", "analytics", "privacy", "cdc"):
        admin.execute(f"ALTER ROLE pacetrellis_{role} NOLOGIN")
        before = snapshot()
        with pytest.raises(RuntimeError, match=f"pacetrellis_{role} has NOLOGIN"):
            migrate.main()
        assert snapshot() == before
        admin.execute(f"ALTER ROLE pacetrellis_{role} LOGIN")
    assert not any("PASSWORD" in sql or "LOGIN" in sql for sql in statements)


@pytest.mark.postgres
def test_interrupted_bootstrap_cannot_report_success(monkeypatch, migration_settings, tmp_path):
    evidence = tmp_path / "evidence.json"
    monkeypatch.setenv("MIGRATION_EVIDENCE_PATH", str(evidence))
    with migration_job(monkeypatch, migration_settings) as (admin, statements):
        admin.execute("CREATE OR REPLACE FUNCTION vector_dims(text) RETURNS int "
                      "AS $$ SELECT 768 $$ LANGUAGE sql")
        with pytest.raises(RuntimeError, match="Unexpected embedding dimension"):
            migrate.main()
        admin.execute("CREATE OR REPLACE FUNCTION vector_dims(text) RETURNS int "
                      "AS $$ SELECT 3072 $$ LANGUAGE sql")
        statements.clear()
        with pytest.raises(RuntimeError, match="NOLOGIN"):
            migrate.main()
        assert not evidence.exists()
        assert not any("ALTER ROLE" in sql or "health check" in sql for sql in statements)
        admin.execute("SELECT count(*) FROM pg_authid WHERE rolname IN "
                      "('pacetrellis_app','pacetrellis_analytics','pacetrellis_privacy',"
                      "'pacetrellis_cdc') AND NOT rolcanlogin AND rolpassword IS NULL")
        assert admin.fetchone()[0] == 4


@pytest.mark.postgres
def test_privacy_login_drift_stops_before_upgrade(monkeypatch, migration_settings):
    with migration_job(monkeypatch, migration_settings) as (admin, statements):
        prefix = migrate.discover_migrations(Path("setup"))[:38]
        with monkeypatch.context() as patch:
            patch.setattr(migrate, "discover_migrations", lambda _: prefix)
            migrate.main()
        statements.clear()
        migration_settings["PRIVACY_DB_USER"] = "other_privacy"
        with pytest.raises(RuntimeError, match="PRIVACY_DB_USER"):
            migrate.main()
        assert not any("CREATE ROLE" in sql or "ALTER ROLE" in sql for sql in statements)
        admin.execute("SELECT count(*) FROM schema_migrations WHERE version LIKE '0039_%'")
        assert admin.fetchone()[0] == 0
        migration_settings["PRIVACY_DB_USER"] = "pacetrellis_privacy"
        migration_settings["SEED_DEMO"] = "false"
        migrate.main()


@pytest.mark.postgres
def test_replay_rejects_privacy_grant_drift(populated_install):
    admin, statements = populated_install
    for change in (
        "REVOKE EXECUTE ON FUNCTION list_pending_analytics_export(integer,integer) "
        "FROM pacetrellis_privacy",
        "GRANT EXECUTE ON FUNCTION list_pending_analytics_export(integer) TO pacetrellis_privacy",
        "GRANT EXECUTE ON FUNCTION list_pending_analytics_export(integer) TO pacetrellis_analytics",
        "GRANT EXECUTE ON FUNCTION apply_activity_export_tokens(jsonb) TO PUBLIC",
    ):
        statements.clear()
        admin.execute("BEGIN")
        try:
            admin.execute(change)
            with pytest.raises(RuntimeError, match="PRIVACY_DB_USER"):
                migrate.main()
            assert not any("CREATE ROLE" in sql or "ALTER ROLE" in sql for sql in statements)
        finally:
            admin.execute("ROLLBACK")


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
