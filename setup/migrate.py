"""Apply the AlloyDB schema from a VPC-connected Cloud Run Job."""

from __future__ import annotations

import json
import os
import re
import uuid
from pathlib import Path

from google.cloud.alloydb.connector import Connector, IPTypes

from pacetrellis.config_values import boolean, note_embedding_spec
from setup.job_guard import approved_instance_uri
from setup.migration_runner import (
    DISPATCH_ROLE,
    LEGACY_DISPATCH_ROLE,
    Cursor,
    Migration,
    apply_migrations,
    bind_note_endpoint,
    discover_migrations,
    installed_templates,
    migration_manifest_sha256,
    plan_migrations,
)

SUBJECT_NAMESPACE = uuid.UUID("2ea7b872-6bc4-4a37-9a58-75fd18d94086")


def required(name: str) -> str:
    value = os.getenv(name, "")
    if not value:
        raise ValueError(f"{name} is required")
    return value


def quote_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def quote_identifier(value: str, setting: str = "ALLOYDB_DATABASE") -> str:
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", value):
        raise ValueError(f"{setting} must be a lowercase PostgreSQL identifier")
    return f'"{value}"'


def verify_note_binding(
    cursor: Cursor,
    applied: tuple[str, ...],
    migrations: list[Migration],
    app_user: str,
    dimensions: int,
    binding: str,
) -> None:
    """Require the installed model, endpoint, command bodies and access boundaries."""
    # Template hashes do not include substitutions. A matching vector width
    # alone cannot establish how previously stored notes were embedded.
    cursor.execute(
        """
        SELECT a.atttypmod, col_description(c.oid, a.attnum),
               a.atttypid = to_regtype('public.vector')
        FROM pg_catalog.pg_class c
        LEFT JOIN pg_catalog.pg_attribute a
          ON a.attrelid = c.oid AND a.attname = 'embedding' AND NOT a.attisdropped
        WHERE c.oid = to_regclass('public.notes')
        """
    )
    existing = cursor.fetchone()
    if not applied and existing is None:
        return
    if not applied or not existing or tuple(existing) != (dimensions, binding, True):
        raise RuntimeError("Existing note schema requires a separate embedding migration")

    # The endpoint may have default arguments. Resolve the same unambiguous
    # name as the baseline GRANT and require a direct grant, even if PUBLIC
    # could execute the provider function by default.
    cursor.execute(
        """
        SELECT 1 FROM pg_catalog.pg_proc p, pg_catalog.pg_roles r
        WHERE p.oid = to_regproc('google_ml.text_embedding') AND r.rolname = %s
          AND p.prokind = 'f' AND p.pronargs >= 2 AND p.pronargs - p.pronargdefaults <= 2
          AND has_schema_privilege(r.oid, p.pronamespace, 'USAGE')
          AND EXISTS (SELECT FROM aclexplode(p.proacl) a
                      WHERE a.grantee = r.oid AND a.privilege_type = 'EXECUTE'
                        AND NOT a.is_grantable)
          AND NOT EXISTS (
            SELECT FROM pg_catalog.pg_proc old, aclexplode(old.proacl) a
            WHERE old.pronamespace = p.pronamespace AND old.proname = 'embedding'
              AND a.grantee = r.oid AND a.privilege_type = 'EXECUTE'
          )
        """,
        (app_user,),
    )
    if cursor.fetchone() is None:
        raise RuntimeError("Existing note embedding endpoint or application grants do not match")

    # Version 0032 makes the original writer private and installs an app-facing
    # command wrapper. Compare the actual PL/pgSQL source with the reviewed,
    # rendered body, including the literal model identifier.
    batched = "0032_bulk_creates" in applied
    for version, source, installed in (
        ("0019_context_search", "context_command", "context_command"),
        ("0028_create_receipts", "create_command", "create_one" if batched else "create_command"),
        ("0032_bulk_creates", "create_command", "create_command"),
    ):
        if version not in applied:
            continue
        sql = next(m.sql for m in migrations if m.version == version)
        definition = sql.split(f"CREATE FUNCTION {source}(", 1)[1]
        body = definition.split("AS $$", 1)[1].split("$$;", 1)[0]
        app_executable = installed != "create_one"
        cursor.execute(
            """
            SELECT p.prosrc FROM pg_catalog.pg_proc p, pg_catalog.pg_roles r
            WHERE p.oid = to_regprocedure(%s) AND r.rolname = %s
              AND p.prosecdef AND p.proowner <> r.oid AND p.proacl IS NOT NULL
              AND p.prolang = (SELECT oid FROM pg_catalog.pg_language WHERE lanname = 'plpgsql')
              AND p.proconfig = ARRAY['search_path=pg_catalog, public, pg_temp']
              AND has_function_privilege(r.oid, p.oid, 'EXECUTE') = %s
              AND EXISTS (SELECT FROM aclexplode(p.proacl) a WHERE a.grantee = r.oid) = %s
              AND NOT EXISTS (
                SELECT FROM aclexplode(p.proacl) a
                WHERE a.grantee NOT IN (p.proowner, r.oid) OR a.is_grantable
              )
            """,
            (
                f"public.{installed}(uuid,uuid,text,jsonb)",
                app_user,
                app_executable,
                app_executable,
            ),
        )
        row = cursor.fetchone()
        if not row or row[0] != body:
            raise RuntimeError(f"Existing note command or grants do not match: {installed}")


def verify_legacy_roles(
    cursor: Cursor, applied: tuple[str, ...], analytics: str, privacy: str, cdc: str,
) -> None:
    """Reject substituted logins before a legacy upgrade can grant them new privileges."""
    # The note binding check already verifies the application's direct grant.
    checks = (
        (1, analytics, "activity_events", "SELECT"),
        (5, privacy, "erase_subject_data(uuid)", "EXECUTE"),
        (6, cdc, "analytics_export_events", "SELECT"),
        (16, LEGACY_DISPATCH_ROLE, "dispatch_command(text,jsonb)", "EXECUTE"),
    )
    for first, role, resource, privilege in checks:
        if len(applied) < first:
            continue
        if privilege == "SELECT":
            query = (
                "SELECT 1 FROM pg_catalog.pg_class c, aclexplode(c.relacl) a "
                "WHERE c.oid = to_regclass(%s) "
            )
        else:
            query = (
                "SELECT 1 FROM pg_catalog.pg_proc p, aclexplode(p.proacl) a "
                "WHERE p.oid = to_regprocedure(%s) "
            )
        cursor.execute(
            query + "AND a.grantee = (SELECT oid FROM pg_roles WHERE rolname = %s) "
            "AND a.privilege_type = %s AND NOT a.is_grantable",
            ("public." + resource, role, privilege),
        )
        if cursor.fetchone() is None:
            raise RuntimeError(f"Legacy database role binding mismatch for {resource}")


def main() -> None:
    instance_uri = approved_instance_uri("migrate")
    # Check the exact templates we will render before credentials or bootstrap DDL.
    setup_dir = Path(__file__).parent
    templates = discover_migrations(setup_dir)
    database = required("ALLOYDB_DATABASE")
    admin_user = required("ADMIN_DB_USER")
    app_user = required("APP_DB_USER")
    analytics_user = required("ANALYTICS_DB_USER")
    privacy_user = required("PRIVACY_DB_USER")
    cdc_user = required("CDC_DB_USER")
    if {DISPATCH_ROLE, LEGACY_DISPATCH_ROLE} & {
        admin_user, app_user, analytics_user, privacy_user, cdc_user,
    }:
        raise ValueError("The dispatch group cannot be used as a database login")
    if len({admin_user, app_user, analytics_user, privacy_user, cdc_user}) != 5:
        raise ValueError("All database logins must be distinct")
    taxonomy_version = required("TAXONOMY_VERSION")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", taxonomy_version):
        raise ValueError("TAXONOMY_VERSION must be a valid SQL identifier")
    embedding_model = required("EMBEDDING_MODEL")
    embedding_dimensions = note_embedding_spec(embedding_model, required("EMBEDDING_DIMENSIONS"))
    admin_password = required("ADMIN_DB_PASSWORD")
    login_passwords = {
        app_user: required("APP_DB_PASSWORD"),
        analytics_user: required("ANALYTICS_DB_PASSWORD"),
        privacy_user: required("PRIVACY_DB_PASSWORD"),
        cdc_user: required("CDC_DB_PASSWORD"),
    }
    try:
        analytics_timeout_ms = int(required("ANALYTICS_QUERY_TIMEOUT_SECONDS")) * 1000
    except ValueError as error:
        raise ValueError("ANALYTICS_QUERY_TIMEOUT_SECONDS must be an integer") from error
    if analytics_timeout_ms < 1000:
        raise ValueError("ANALYTICS_QUERY_TIMEOUT_SECONDS must be positive")
    default_tenant_id = str(uuid.UUID(required("DEFAULT_TENANT_ID")))
    seed_demo = boolean("SEED_DEMO", required("SEED_DEMO"))
    auth_mode = required("AUTH_MODE")
    if auth_mode == "identity_platform":
        identity_project = required("IDENTITY_PLATFORM_PROJECT_ID")
        bootstrap_external_subject = required("BOOTSTRAP_IDP_SUBJECT")
        if bootstrap_external_subject.startswith("replace-"):
            raise ValueError("BOOTSTRAP_IDP_SUBJECT is still a placeholder")
        bootstrap_issuer = f"https://securetoken.google.com/{identity_project}"
        bootstrap_subject_id = str(
            uuid.uuid5(
                SUBJECT_NAMESPACE,
                f"{bootstrap_issuer}\x1f{bootstrap_external_subject}",
            )
        )
    elif auth_mode == "disabled":
        bootstrap_issuer = "urn:pacetrellis:local-demo"
        bootstrap_external_subject = "local-demo"
        bootstrap_subject_id = str(uuid.UUID(required("DEMO_SUBJECT_ID")))
    else:
        raise ValueError("AUTH_MODE must be identity_platform or disabled")

    connector = Connector()
    if database != "postgres":
        bootstrap = connector.connect(
            instance_uri,
            "pg8000",
            user=admin_user,
            password=admin_password,
            db="postgres",
            ip_type=IPTypes.PRIVATE,
        )
        try:
            bootstrap.autocommit = True
            cursor = bootstrap.cursor()
            # The session lock is released when this bootstrap connection closes.
            cursor.execute("SELECT pg_advisory_lock(hashtext('productivity_database_bootstrap'))")
            cursor.execute("SELECT pg_advisory_lock(hashtext('pacetrellis_database_bootstrap'))")
            cursor.execute("SELECT 1 FROM pg_database WHERE datname = %s", (database,))
            if cursor.fetchone() is None:
                if database == "pacetrellis":
                    cursor.execute(
                        "SELECT 1 FROM pg_database WHERE datname='productivity_platform'"
                    )
                    if cursor.fetchone() is not None:
                        raise RuntimeError(
                            "Legacy database found. Review the original ALLOYDB_DATABASE "
                            "before creating another database."
                        )
                cursor.execute(f"CREATE DATABASE {quote_identifier(database)}")
        finally:
            bootstrap.close()

    connection = connector.connect(
        instance_uri,
        "pg8000",
        user=admin_user,
        password=admin_password,
        db=database,
        ip_type=IPTypes.PRIVATE,
    )
    try:
        connection.autocommit = True
        cursor = connection.cursor()
        # Hold the runner's reentrant session lock through role bootstrap, the
        # before/after plans and all postchecks. Closing the connection releases it.
        cursor.execute("SELECT pg_advisory_lock(hashtext('productivity_schema_migrations'))")
        cursor.execute("SELECT pg_advisory_lock(hashtext('pacetrellis_schema_migrations'))")
        # History uses template checksums, independent of role and tenant substitution.
        release_manifest = migration_manifest_sha256(templates)
        templates, legacy = installed_templates(cursor, templates)
        initial_plan = plan_migrations(cursor, templates)
        prefix = "productivity" if legacy else "pacetrellis"
        dispatch_role = LEGACY_DISPATCH_ROLE if legacy else DISPATCH_ROLE
        role_identifiers = {
            app_user: quote_identifier(app_user, "APP_DB_USER"),
            analytics_user: quote_identifier(analytics_user, "ANALYTICS_DB_USER"),
            privacy_user: quote_identifier(privacy_user, "PRIVACY_DB_USER"),
            cdc_user: quote_identifier(cdc_user, "CDC_DB_USER"),
            dispatch_role: quote_identifier(dispatch_role, "dispatch group"),
        }
        replacements = {
            "__EMBEDDING_DIMENSIONS__": str(embedding_dimensions),
            "__EMBEDDING_MODEL__": embedding_model,
            "__DEFAULT_TENANT_ID__": default_tenant_id,
            "__BOOTSTRAP_SUBJECT_ID__": bootstrap_subject_id,
            "__BOOTSTRAP_ISSUER__": bootstrap_issuer.replace("'", "''"),
            "__BOOTSTRAP_EXTERNAL_SUBJECT__": bootstrap_external_subject.replace(
                "'", "''"
            ),
            "__TAXONOMY_VERSION__": taxonomy_version,
            f"{prefix}_app": role_identifiers[app_user],
            f"{prefix}_analytics": role_identifiers[analytics_user],
            f"{prefix}_privacy": role_identifiers[privacy_user],
            f"{prefix}_cdc": role_identifiers[cdc_user],
        }
        binding = f"{prefix}:google_ml.text_embedding:{embedding_model}:{embedding_dimensions}"
        migrations = []
        for migration in templates:
            sql = bind_note_endpoint(migration.sql)
            for placeholder, value in replacements.items():
                sql = sql.replace(placeholder, value)
            # Record the approved binding only in the fresh baseline transaction.
            # Never stamp an existing installation with assumed provenance.
            if migration.version == "0001_baseline":
                sql += f"\nCOMMENT ON COLUMN public.notes.embedding IS {quote_literal(binding)};"
            migrations.append(
                Migration(
                    migration.version,
                    migration.path,
                    sql,
                    migration.checksum,
                )
            )
        verify_note_binding(
            cursor, initial_plan.applied, migrations, app_user, embedding_dimensions, binding
        )

        if legacy:
            verify_legacy_roles(
                cursor, initial_plan.applied, analytics_user, privacy_user, cdc_user
            )

        created_logins = []
        for role, identifier in role_identifiers.items():
            cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
            if cursor.fetchone() is None:
                cursor.execute(f"CREATE ROLE {identifier} NOLOGIN")
                if role in login_passwords:
                    created_logins.append(role)

        # Never take over an existing login, privileged group or indirect grant.
        # The dispatch login and its secret are separate release-time decisions.
        cursor.execute(
            "SELECT 1 FROM pg_roles d WHERE d.rolname = %s AND ("
            "d.rolcanlogin OR d.rolsuper OR d.rolcreatedb OR d.rolcreaterole "
            "OR d.rolreplication OR d.rolbypassrls "
            "OR EXISTS (SELECT 1 FROM pg_auth_members m WHERE m.member=d.oid) "
            "OR EXISTS (SELECT 1 FROM pg_roles a WHERE a.rolname IN (%s,%s,%s,%s) "
            "AND pg_has_role(a.oid,d.oid,'MEMBER')))",
            (dispatch_role, app_user, analytics_user, privacy_user, cdc_user),
        )
        if cursor.fetchone() is not None:
            raise RuntimeError("Unsafe database membership or privileges on the dispatch group")

        completed = apply_migrations(cursor, migrations)
        final_plan = plan_migrations(cursor, migrations)
        if final_plan.pending:
            raise RuntimeError("migration verification found unapplied versions")
        if completed:
            verify_note_binding(
                cursor, final_plan.applied, migrations, app_user, embedding_dimensions, binding
            )
        analytics_timeout = quote_literal(f"{analytics_timeout_ms}ms")
        cursor.execute(
            f"ALTER ROLE {role_identifiers[analytics_user]} "
            f"SET statement_timeout = {analytics_timeout}"
        )
        cursor.execute(
            f"ALTER ROLE {role_identifiers[analytics_user]} "
            f"SET idle_in_transaction_session_timeout = {analytics_timeout}"
        )
        if seed_demo:
            seed = (setup_dir / "seed_demo.sql").read_text(encoding="utf-8")
            seed = seed.replace("__EMBEDDING_MODEL__", embedding_model)
            seed = seed.replace("__DEFAULT_TENANT_ID__", default_tenant_id)
            seed = seed.replace("__BOOTSTRAP_SUBJECT_ID__", bootstrap_subject_id)
            cursor.execute(seed)
        cursor.execute(
            "SELECT vector_dims(google_ml.text_embedding(%s, 'health check')::vector)",
            (embedding_model,),
        )
        dimensions = cursor.fetchone()[0]
        if dimensions != embedding_dimensions:
            raise RuntimeError(f"Unexpected embedding dimension: {dimensions}")
        # Only activate accounts created by this execution. An existing NOLOGIN
        # may be deliberate, even if a previous bootstrap was interrupted.
        for role in created_logins:
            cursor.execute(
                f"ALTER ROLE {role_identifiers[role]} LOGIN PASSWORD "
                f"{quote_literal(login_passwords[role])}"
            )
        evidence = initial_plan.evidence(completed)
        evidence["manifest_sha256"] = release_manifest
        evidence["installed_manifest_sha256"] = final_plan.manifest_sha256
        evidence["lineage"] = "6e1d550" if legacy else "pacetrellis"
        evidence["dispatch_role"] = dispatch_role
        evidence["final_applied_versions"] = list(final_plan.applied)
        evidence["postchecks_passed"] = True
        rendered_evidence = json.dumps(evidence, sort_keys=True)
        evidence_path = os.getenv("MIGRATION_EVIDENCE_PATH", "")
        if evidence_path:
            Path(evidence_path).write_text(rendered_evidence + "\n", encoding="utf-8")
        print(rendered_evidence)
        print(f"[OK] Applied migrations: {completed or ['none']}")
        print("[OK] PaceTrellis database migration passed")
    finally:
        connection.close()
        connector.close()


if __name__ == "__main__":
    main()
