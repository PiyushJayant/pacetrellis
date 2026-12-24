"""Exercise operational SQL as the real app role on disposable CI PostgreSQL."""

import os
import uuid
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pg8000.dbapi
import pytest
import yaml

from setup.migration_runner import apply_migrations, discover_migrations

TENANT = "11111111-1111-4111-8111-111111111111"
OWNER = "22222222-2222-4222-8222-222222222222"


def render(sql):
    return (
        sql.replace("__DEFAULT_TENANT_ID__", TENANT)
        .replace("__BOOTSTRAP_SUBJECT_ID__", OWNER)
        .replace("__BOOTSTRAP_ISSUER__", "test")
        .replace("__BOOTSTRAP_EXTERNAL_SUBJECT__", "owner")
        .replace("__TAXONOMY_VERSION__", "test_v1")
        .replace("__EMBEDDING_MODEL__", "test-model")
        .replace("${DEFAULT_PAGE_SIZE}", "20")
        .replace("${DEFAULT_TIMEZONE}", "UTC")
    )


def connect(database):
    return pg8000.dbapi.connect(
        host=os.environ["TEST_POSTGRES_HOST"],
        port=int(os.getenv("TEST_POSTGRES_PORT", "5432")),
        database=database,
        user=os.getenv("TEST_POSTGRES_USER", "postgres"),
        password=os.getenv("TEST_POSTGRES_PASSWORD", "postgres"),
    )


def add_member_and_tenant(cursor, *, member, external_subject, other_tenant, other_owner):
    """Create a peer and an independent tenant with the requested owner."""
    cursor.execute(
        "SELECT * FROM provision_tenant_member(%s,%s,%s,'test',%s,'member')",
        (TENANT, OWNER, member, external_subject),
    )
    cursor.execute("INSERT INTO tenants(id,name) VALUES(%s,'other')", (other_tenant,))
    cursor.execute(
        "INSERT INTO tenant_memberships(tenant_id,subject_id,role) VALUES(%s,%s,'owner')",
        (other_tenant, other_owner),
    )


@contextmanager
def operational_database(*, through=None):
    """Give real connections a common committed fixture in a disposable test cluster."""
    admin = connect(os.getenv("TEST_POSTGRES_DATABASE", "postgres"))
    admin.autocommit = True
    control = admin.cursor()
    database = f"test_tasks_{uuid.uuid4().hex}"
    created_roles = []
    connection = None
    created = False
    try:
        control.execute(f"CREATE DATABASE {database}")
        created = True
        for role in ("app", "analytics", "privacy", "cdc", "dispatch"):
            control.execute(f"CREATE ROLE productivity_{role} NOLOGIN")
            created_roles.append(role)
        connection = connect(database)
        connection.autocommit = True
        cursor = connection.cursor()
        migrations = []
        for migration in discover_migrations(Path("setup"))[:through]:
            sql = render(migration.sql)
            if migration.version == "0001_baseline":
                # Stock PostgreSQL has neither AlloyDB extension. Substitute
                # just the vector type and embedding call, keeping all grants,
                # triggers, membership functions and constraints intact.
                sql = sql.replace(
                    "CREATE EXTENSION IF NOT EXISTS vector;",
                    "CREATE DOMAIN vector AS TEXT;",
                ).replace("VECTOR(__EMBEDDING_DIMENSIONS__)", "vector")
                sql = sql.replace(
                    "CREATE EXTENSION IF NOT EXISTS google_ml_integration;",
                    "CREATE SCHEMA google_ml; "
                    "CREATE FUNCTION google_ml.embedding(text, text) RETURNS vector "
                    "LANGUAGE sql AS $$ SELECT 'test-vector'::vector $$;",
                )
            migrations.append(replace(migration, sql=sql))
        assert apply_migrations(cursor, migrations) == [item.version for item in migrations]
        assert apply_migrations(cursor, migrations) == []
        cursor.close()
        connection.autocommit = False
        yield connection
    finally:
        if connection is not None:
            connection.close()
        try:
            if created:
                control.execute(f"DROP DATABASE {database}")
            for role in created_roles:
                control.execute(f"DROP ROLE productivity_{role}")
        finally:
            admin.close()


@pytest.mark.skipif(not os.getenv("TEST_POSTGRES_HOST"), reason="requires disposable PostgreSQL")
def test_bootstrap_and_toolbox_role_without_subject_table_access():
    with operational_database() as connection:
        cursor = connection.cursor()
        seed = render(Path("setup/seed_demo.sql").read_text(encoding="utf-8"))
        cursor.execute(seed)
        cursor.execute(seed)
        for table in ("tasks", "notes", "events"):
            cursor.execute(
                f"SELECT tenant_id, created_by_subject_id FROM {table}"
            )
            assert [(str(t), str(s)) for t, s in cursor.fetchall()] == [(TENANT, OWNER)]
        cursor.execute("SELECT count(*) FROM activity_events WHERE NOT is_synthetic")
        assert cursor.fetchone()[0] == 0

        tools = yaml.safe_load(Path("mcp_toolbox/tools.yaml").read_text(encoding="utf-8"))["tools"]
        cursor.execute("SET LOCAL ROLE productivity_app")
        cursor.execute("SELECT has_any_column_privilege(current_user, 'subjects', 'SELECT')")
        assert not cursor.fetchone()[0]
        cursor.execute("PREPARE scoped_list AS " + render(tools["list_tasks"]["statement"]))
        cursor.execute(
            "PREPARE scoped_update AS " + render(tools["update_task_status"]["statement"])
        )
        listing = f"EXECUTE scoped_list('all', '{TENANT}', '{OWNER}')"
        cursor.execute(listing)
        task_id = cursor.fetchone()[0]
        update = f"EXECUTE scoped_update({task_id}, 'done', '{TENANT}', '{OWNER}')"
        cursor.execute(update)
        assert cursor.fetchone()[2] == "done"

        cursor.execute("RESET ROLE")
        cursor.execute("UPDATE tenant_memberships SET role = 'viewer'")
        cursor.execute("SET LOCAL ROLE productivity_app")
        cursor.execute(listing)
        assert cursor.fetchone()[0] == task_id
        cursor.execute(update)
        assert not cursor.fetchall()
        cursor.execute("RESET ROLE")
        cursor.execute("UPDATE subjects SET disabled_at = now()")
        cursor.execute("SET LOCAL ROLE productivity_app")
        cursor.execute(listing)
        assert not cursor.fetchall()
        connection.rollback()
        cursor.close()


@pytest.mark.skipif(not os.getenv("TEST_POSTGRES_HOST"), reason="requires disposable PostgreSQL")
def test_personal_specialist_tools_require_both_creator_and_tenant():
    """Run the actual Toolbox statements, including bulk calls with a mixed selection."""
    tools = yaml.safe_load(Path("mcp_toolbox/tools.yaml").read_text(encoding="utf-8"))["tools"]
    peer, other = str(uuid.uuid4()), str(uuid.uuid4())
    with operational_database() as connection:
        cursor = connection.cursor()
        add_member_and_tenant(
            cursor, member=peer, external_subject="peer", other_tenant=other,
            other_owner=OWNER,
        )
        # Give every synthetic vector a perfect match, so only the ownership
        # predicates can exclude someone else's notes from semantic search.
        cursor.execute(
            "CREATE FUNCTION test_distance(vector,vector) RETURNS double precision "
            "LANGUAGE sql AS $$ SELECT 0::double precision $$"
        )
        cursor.execute(
            "CREATE OPERATOR public.<=> (LEFTARG=vector,RIGHTARG=vector,FUNCTION=test_distance)"
        )
        cursor.execute("SET LOCAL ROLE productivity_app")

        def ids(tool, *args, tenant=TENANT, actor=OWNER):
            params = (*args, tenant, actor)
            if tool.startswith("create_"):
                params += ("a" * 64, "b" * 64)
            statement = render(tools[tool]["statement"]).replace("${EMBEDDING_MODEL}", "test-model")
            cursor.execute(statement, params)
            return [row[0] for row in cursor.fetchall()]

        for kind, fields, query in (
            ("task", ("Task", "", "medium", "", ""), "all"),
            ("note", ("Note", "Private", "study"), "study"),
            ("event", ("Event", "2027-01-01", "10:00", 30, ""), "2027-01-01"),
        ):
            create, listing = f"create_{kind}", f"list_{kind}s"
            (own,) = ids(create, *fields)
            (theirs,) = ids(create, *fields, actor=peer)
            (elsewhere,) = ids(create, *fields, tenant=other)
            assert ids(listing, query) == [own]
            assert ids(listing, query, actor=peer) == [theirs]
            assert ids(listing, query, tenant=other) == [elsewhere]
            if kind == "note":
                assert ids("search_notes_semantic", "private") == [own]
                assert ids("search_notes_semantic", "private", actor=peer) == [theirs]

            selection = f"{own},{theirs},{elsewhere}"
            if kind == "task":
                assert ids("update_task_status", theirs, "done") == []
                assert ids("update_task_status", elsewhere, "done") == []
                assert ids("update_tasks_status", selection, "done") == [own]
                assert ids(listing, "pending", actor=peer) == [theirs]
                assert ids(listing, "pending", tenant=other) == [elsewhere]
            assert ids(f"delete_{kind}", theirs) == []
            assert ids(f"delete_{kind}", elsewhere) == []
            assert ids(f"delete_{kind}s", selection) == [own]
            assert ids(listing, query) == []
            assert ids(listing, query, actor=peer) == [theirs]
            assert ids(listing, query, tenant=other) == [elsewhere]

        cursor.execute("SELECT * FROM revoke_tenant_member(%s,%s,%s)", (TENANT, OWNER, peer))
        assert ids("list_tasks", "all", actor=peer) == []
        assert ids("list_notes", "", actor=peer) == []
        assert ids("search_notes_semantic", "private", actor=peer) == []
        assert ids("list_events", "", actor=peer) == []
