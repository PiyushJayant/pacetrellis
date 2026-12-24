"""Apply the AlloyDB schema from a VPC-connected Cloud Run Job."""

from __future__ import annotations

import json
import os
import re
import uuid
from pathlib import Path

from google.cloud.alloydb.connector import Connector, IPTypes

from productivity_intelligence.config_values import boolean, note_embedding_spec
from setup.job_guard import approved_instance_uri
from setup.migration_runner import (
    Migration,
    apply_migrations,
    bind_note_endpoint,
    discover_migrations,
    plan_migrations,
)

SUBJECT_NAMESPACE = uuid.UUID("2ea7b872-6bc4-4a37-9a58-75fd18d94086")
DISPATCH_ROLE = "productivity_dispatch"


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
    if DISPATCH_ROLE in {admin_user, app_user, analytics_user, privacy_user, cdc_user}:
        raise ValueError("The dispatch group cannot be used as a database login")
    if analytics_user in {admin_user, app_user, privacy_user, cdc_user}:
        raise ValueError("The reporting login must be distinct from other database roles")
    taxonomy_version = required("TAXONOMY_VERSION")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", taxonomy_version):
        raise ValueError("TAXONOMY_VERSION must be a valid SQL identifier")
    embedding_model = required("EMBEDDING_MODEL")
    embedding_dimensions = note_embedding_spec(embedding_model, required("EMBEDDING_DIMENSIONS"))
    admin_password = required("ADMIN_DB_PASSWORD")
    app_password = required("APP_DB_PASSWORD")
    analytics_password = required("ANALYTICS_DB_PASSWORD")
    privacy_password = required("PRIVACY_DB_PASSWORD")
    cdc_password = required("CDC_DB_PASSWORD")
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
        bootstrap_issuer = "urn:productivity-intelligence:local-demo"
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
            cursor.execute("SELECT 1 FROM pg_database WHERE datname = %s", (database,))
            if cursor.fetchone() is None:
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
        # History uses template checksums, independent of role and tenant substitution.
        initial_plan = plan_migrations(cursor, templates)
        # A previous installation may have used different runtime substitutions.
        # Never rotate its logins or mix incompatible embeddings on a fresh setup.
        cursor.execute(
            "SELECT a.atttypmod FROM pg_catalog.pg_attribute a "
            "WHERE a.attrelid = to_regclass('public.notes') "
            "AND a.attname = 'embedding' AND NOT a.attisdropped"
        )
        existing = cursor.fetchone()
        if (existing and existing[0] != embedding_dimensions) or (
            initial_plan.applied and not existing
        ):
            raise RuntimeError("Existing note schema requires a separate embedding migration")
        role_identifiers = {
            app_user: quote_identifier(app_user, "APP_DB_USER"),
            analytics_user: quote_identifier(analytics_user, "ANALYTICS_DB_USER"),
            privacy_user: quote_identifier(privacy_user, "PRIVACY_DB_USER"),
            cdc_user: quote_identifier(cdc_user, "CDC_DB_USER"),
            DISPATCH_ROLE: quote_identifier(DISPATCH_ROLE, "dispatch group"),
        }
        created_analytics_role = False
        for role, identifier in role_identifiers.items():
            cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
            if cursor.fetchone() is None:
                cursor.execute(f"CREATE ROLE {identifier} NOLOGIN")
                if role == analytics_user:
                    created_analytics_role = True

        # Never take over an existing login, privileged group or indirect grant.
        # The dispatch login and its secret are separate release-time decisions.
        cursor.execute(
            "SELECT 1 FROM pg_roles d WHERE d.rolname = %s AND ("
            "d.rolcanlogin OR d.rolsuper OR d.rolcreatedb OR d.rolcreaterole "
            "OR d.rolreplication OR d.rolbypassrls "
            "OR EXISTS (SELECT 1 FROM pg_auth_members m WHERE m.member=d.oid) "
            "OR EXISTS (SELECT 1 FROM pg_roles a WHERE a.rolname IN (%s,%s,%s,%s) "
            "AND pg_has_role(a.oid,d.oid,'MEMBER')))",
            (DISPATCH_ROLE, app_user, analytics_user, privacy_user, cdc_user),
        )
        if cursor.fetchone() is not None:
            raise RuntimeError("Unsafe database membership or privileges on the dispatch group")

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
            "productivity_app": role_identifiers[app_user],
            "productivity_analytics": role_identifiers[analytics_user],
            "productivity_privacy": role_identifiers[privacy_user],
            "productivity_cdc": role_identifiers[cdc_user],
        }
        migrations = []
        for migration in templates:
            sql = bind_note_endpoint(migration.sql)
            for placeholder, value in replacements.items():
                sql = sql.replace(placeholder, value)
            migrations.append(
                Migration(
                    migration.version,
                    migration.path,
                    sql,
                    migration.checksum,
                )
            )
        completed = apply_migrations(cursor, migrations)
        final_plan = plan_migrations(cursor, migrations)
        if final_plan.pending:
            raise RuntimeError("migration verification found unapplied versions")
        analytics_timeout = quote_literal(f"{analytics_timeout_ms}ms")
        cursor.execute(
            f"ALTER ROLE {role_identifiers[analytics_user]} "
            f"SET statement_timeout = {analytics_timeout}"
        )
        cursor.execute(
            f"ALTER ROLE {role_identifiers[analytics_user]} "
            f"SET idle_in_transaction_session_timeout = {analytics_timeout}"
        )
        cursor.execute(
            f"ALTER ROLE {role_identifiers[app_user]} "
            f"LOGIN PASSWORD {quote_literal(app_password)}"
        )
        # An upgrade must preserve both the prior credential and any intentional
        # NOLOGIN state. Rollover uses a separately approved candidate login.
        if created_analytics_role:
            cursor.execute(
                f"ALTER ROLE {role_identifiers[analytics_user]} LOGIN PASSWORD "
                f"{quote_literal(analytics_password)}"
            )
        cursor.execute(
            f"ALTER ROLE {role_identifiers[privacy_user]} LOGIN PASSWORD "
            f"{quote_literal(privacy_password)}"
        )
        cursor.execute(
            f"ALTER ROLE {role_identifiers[cdc_user]} LOGIN PASSWORD "
            f"{quote_literal(cdc_password)}"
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
        evidence = initial_plan.evidence(completed)
        evidence["final_applied_versions"] = list(final_plan.applied)
        evidence["postchecks_passed"] = True
        rendered_evidence = json.dumps(evidence, sort_keys=True)
        evidence_path = os.getenv("MIGRATION_EVIDENCE_PATH", "")
        if evidence_path:
            Path(evidence_path).write_text(rendered_evidence + "\n", encoding="utf-8")
        print(rendered_evidence)
        print(f"[OK] Applied migrations: {completed or ['none']}")
        print("[OK] Productivity Intelligence database migration passed")
    finally:
        connection.close()
        connector.close()


if __name__ == "__main__":
    main()
