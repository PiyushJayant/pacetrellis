"""Create versioned BigQuery analytics contracts over AlloyDB federation."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from google.api_core.exceptions import NotFound
from google.cloud import bigquery

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from setup.cloud_guard import require_phase5  # noqa: E402

_IDENTIFIER_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_UNSCOPED_VIEW_RE = re.compile(
    r"\bCREATE\s+(?:OR\s+REPLACE\s+)?VIEW\b|\btask_summary\b|\bdaily_activity\b",
    re.IGNORECASE,
)


def required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ValueError(f"{name} environment variable is required")
    return value


def positive_int_env(name: str) -> int:
    raw = required_env(name)
    try:
        value = int(raw)
    except ValueError as error:
        raise ValueError(f"{name} must be an integer") from error
    if value < 1:
        raise ValueError(f"{name} must be greater than zero")
    return value


def routine_checksum(sql: str) -> str:
    return hashlib.sha256(sql.encode("utf-8")).hexdigest()


def render_procedure_sql(
    project_id: str,
    dataset_id: str,
    connection_id: str,
    procedure_id: str,
    timezone: str,
    max_range_days: int,
    retention_days: int,
) -> str:
    try:
        ZoneInfo(timezone)
    except ZoneInfoNotFoundError as error:
        raise ValueError("DEFAULT_TIMEZONE must be a valid IANA timezone") from error
    if "'" in timezone:
        raise ValueError("DEFAULT_TIMEZONE contains unsupported characters")
    if not _IDENTIFIER_RE.fullmatch(procedure_id):
        raise ValueError("BIGQUERY_ANALYTICS_PROCEDURE must be a SQL identifier")
    if max_range_days < 1:
        raise ValueError("ANALYTICS_MAX_RANGE_DAYS must be greater than zero")
    if retention_days < 1:
        raise ValueError("PRIVACY_RETENTION_DAYS must be greater than zero")
    connection = f"{project_id}.{connection_id}"
    # Restrict the ledger to the requesting subject before both the creation
    # cohort and event counts are calculated. Never query anonymous rollups here.
    return f'''
    CREATE OR REPLACE PROCEDURE
      `{project_id}.{dataset_id}.{procedure_id}`(
        p_start_date DATE,
        p_end_date DATE,
        p_grain STRING,
        p_tenant_id STRING,
        p_subject_id STRING
      )
    BEGIN
      DECLARE remote_sql STRING;
      DECLARE period_expression STRING;
      DECLARE period_format STRING;
      DECLARE connection_name STRING DEFAULT '{connection}';
      DECLARE exclusive_end DATE;

      IF p_start_date IS NULL OR p_end_date IS NULL THEN
        RAISE USING MESSAGE = 'start_date and end_date are required';
      END IF;
      IF p_tenant_id IS NULL OR NOT REGEXP_CONTAINS(
        p_tenant_id,
        r'^[0-9a-f]{{8}}-[0-9a-f]{{4}}-[1-5][0-9a-f]{{3}}-[89ab][0-9a-f]{{3}}-[0-9a-f]{{12}}$'
      ) THEN
        RAISE USING MESSAGE = 'tenant identity is invalid';
      END IF;
      IF p_subject_id IS NULL OR NOT REGEXP_CONTAINS(
        p_subject_id,
        r'^[0-9a-f]{{8}}-[0-9a-f]{{4}}-[1-5][0-9a-f]{{3}}-[89ab][0-9a-f]{{3}}-[0-9a-f]{{12}}$'
      ) THEN
        RAISE USING MESSAGE = 'subject identity is invalid';
      END IF;
      IF p_end_date < p_start_date THEN
        RAISE USING MESSAGE = 'end_date must not be before start_date';
      END IF;
      IF DATE_DIFF(p_end_date, p_start_date, DAY) + 1 > {max_range_days} THEN
        RAISE USING MESSAGE =
          'requested analytics period exceeds the configured maximum';
      END IF;
      IF TIMESTAMP(p_start_date, '{timezone}') <
          TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL {retention_days} DAY) THEN
        RAISE USING MESSAGE = 'requested period exceeds raw activity retention';
      END IF;
      IF p_grain = 'day' THEN
        SET period_expression =
          "(e.occurred_at AT TIME ZONE '{timezone}')::date";
        SET period_format = 'YYYY-MM-DD';
      ELSEIF p_grain = 'month' THEN
        SET period_expression =
          "date_trunc('month', e.occurred_at AT TIME ZONE "
          || "'{timezone}')::date";
        SET period_format = 'YYYY-MM';
      ELSE
        RAISE USING MESSAGE = 'grain must be day or month';
      END IF;

      SET exclusive_end = DATE_ADD(p_end_date, INTERVAL 1 DAY);
      SET remote_sql = FORMAT("""
        WITH bounds AS (
          SELECT
            (DATE '%s'::timestamp AT TIME ZONE '{timezone}') AS start_at,
            (DATE '%s'::timestamp AT TIME ZONE '{timezone}') AS end_at
        ),
        scoped_events AS (
          SELECT
            e.id,
            e.occurred_at,
            e.entity_type,
            e.entity_id,
            e.event_type,
            %s AS period
          FROM activity_events AS e
          CROSS JOIN bounds AS b
          WHERE e.occurred_at >= b.start_at
            AND e.occurred_at < b.end_at
            AND e.tenant_id = '%s'::uuid
            AND e.subject_id = '%s'::uuid
            AND EXISTS (
              SELECT 1
              FROM tenant_memberships AS m
              JOIN tenants AS t ON t.id = m.tenant_id
              WHERE m.tenant_id = e.tenant_id
                AND m.subject_id = e.subject_id
                AND t.status = 'active'
                AND m.status = 'active'
                AND public.reporting_actor_active(m.tenant_id, m.subject_id)
            )
            AND NOT e.is_synthetic
        ),
        created AS (
          SELECT entity_id, period
          FROM scoped_events
          WHERE entity_type = 'task' AND event_type = 'task_created'
        ),
        latest_status AS (
          SELECT DISTINCT ON (e.entity_id)
            e.entity_id,
            CASE e.event_type
              WHEN 'task_created' THEN 'pending'
              WHEN 'task_pending' THEN 'pending'
              WHEN 'task_in_progress' THEN 'in_progress'
              WHEN 'task_completed' THEN 'done'
            END AS status
          FROM scoped_events AS e
          WHERE e.entity_type = 'task'
            AND e.event_type IN (
              'task_created', 'task_pending', 'task_in_progress',
              'task_completed'
            )
          ORDER BY e.entity_id, e.occurred_at DESC, e.id DESC
        ),
        task AS (
          SELECT
            c.period,
            COUNT(*)::bigint AS total_tasks,
            COUNT(*) FILTER (WHERE s.status = 'done')::bigint
              AS completed_tasks,
            COUNT(*) FILTER (WHERE s.status = 'pending')::bigint
              AS pending_tasks,
            COUNT(*) FILTER (WHERE s.status = 'in_progress')::bigint
              AS in_progress_tasks
          FROM created AS c
          JOIN latest_status AS s USING (entity_id)
          GROUP BY c.period
        ),
        activity AS (
          SELECT
            period,
            COUNT(*) FILTER (WHERE event_type = 'task_created')::bigint
              AS tasks_created,
            COUNT(*) FILTER (WHERE event_type = 'task_completed')::bigint
              AS tasks_completed,
            COUNT(*) FILTER (WHERE event_type = 'note_created')::bigint
              AS notes_created,
            COUNT(*) FILTER (WHERE event_type = 'event_scheduled')::bigint
              AS events_scheduled
          FROM scoped_events
          WHERE event_type IN (
            'task_created', 'task_completed', 'note_created', 'event_scheduled'
          )
          GROUP BY period
        )
        SELECT
          to_char(COALESCE(t.period, a.period), '%s') AS period,
          COALESCE(t.total_tasks, 0)::bigint AS total_tasks,
          COALESCE(t.completed_tasks, 0)::bigint AS completed_tasks,
          COALESCE(t.pending_tasks, 0)::bigint AS pending_tasks,
          COALESCE(t.in_progress_tasks, 0)::bigint AS in_progress_tasks,
          COALESCE(t.completed_tasks, 0)::double precision
            / NULLIF(COALESCE(t.total_tasks, 0), 0)::double precision
              AS completion_rate,
          COALESCE(a.tasks_created, 0)::bigint AS tasks_created,
          COALESCE(a.tasks_completed, 0)::bigint AS tasks_completed,
          COALESCE(a.notes_created, 0)::bigint AS notes_created,
          COALESCE(a.events_scheduled, 0)::bigint AS events_scheduled,
          'personal_v1:{timezone}'::text AS reporting_contract
        FROM task AS t
        FULL OUTER JOIN activity AS a USING (period)
        ORDER BY COALESCE(t.period, a.period)
      """,
        FORMAT_DATE('%F', p_start_date),
        FORMAT_DATE('%F', exclusive_end),
        period_expression,
        p_tenant_id,
        p_subject_id,
        period_format
      );

      -- %T renders each string as a valid GoogleSQL literal, including quotes
      -- inside the PostgreSQL statement. No model-authored SQL reaches here.
      EXECUTE IMMEDIATE FORMAT(
        "SELECT * FROM EXTERNAL_QUERY(%T, %T)",
        connection_name,
        remote_sql
      );
    END
    '''


def snapshot_routine(
    client: bigquery.Client,
    project_id: str,
    dataset_id: str,
    procedure_id: str,
    snapshot_dir: Path,
) -> Path | None:
    """Persist the existing procedure definition and SHA-256 before replacement."""
    target = f"{project_id}.{dataset_id}.{procedure_id}"
    try:
        routine = client.get_routine(target)
    except NotFound:
        return None
    body = str(routine.body or "")
    if not body.strip():
        raise ValueError("existing routine body is empty; refusing unrecoverable replace")
    def _type_name(kind: object) -> str:
        return str(getattr(kind, "name", kind))

    sql = (
        f"CREATE OR REPLACE PROCEDURE `{target}`(\n"
        + ",\n".join(
            f"  {arg.name} {_type_name(arg.data_type.type_kind)}"
            for arg in (routine.arguments or [])
        )
        + f"\n)\n{body.strip()}\n"
    )
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    prior_sql = snapshot_dir / "prior.sql"
    prior_sql.write_text(sql, encoding="utf-8")
    metadata = {
        "target": target,
        "ddl_sha256": routine_checksum(sql),
    }
    (snapshot_dir / "prior.json").write_text(
        json.dumps(metadata, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return prior_sql


def rollback_routine(
    project_id: str,
    region: str,
    dataset_id: str,
    procedure_id: str,
    prior_sql_path: Path,
    expected_sha256: str,
) -> None:
    """Restore a checksummed prior procedure definition. Never restore unscoped views."""
    require_phase5(project_id, "analytics", "deploy", "full")
    if not _IDENTIFIER_RE.fullmatch(procedure_id):
        raise ValueError("BIGQUERY_ANALYTICS_PROCEDURE must be a SQL identifier")
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha256.lower()):
        raise ValueError("expected SHA-256 must be a 64-character hex digest")
    sql = prior_sql_path.read_text(encoding="utf-8")
    if routine_checksum(sql) != expected_sha256.lower():
        raise ValueError("prior routine DDL checksum mismatch")
    if _UNSCOPED_VIEW_RE.search(sql):
        raise ValueError("refusing to restore an unscoped view definition")
    target = f"{project_id}.{dataset_id}.{procedure_id}"
    pattern = r"\s*CREATE\s+OR\s+REPLACE\s+PROCEDURE\s+`" + re.escape(target) + r"`\s*\("
    if not re.match(pattern, sql):
        raise ValueError("prior routine DDL does not match target procedure")
    client = bigquery.Client(project=project_id)
    client.query(sql, location=region).result()
    print(f"[OK] Restored verified prior procedure {target}")


def create_analytics_contracts(
    project_id: str,
    region: str,
    dataset_id: str,
    connection_id: str,
    procedure_id: str,
    timezone: str,
    max_range_days: int,
    *,
    candidate_procedure_id: str | None = None,
    snapshot_dir: Path | None = None,
) -> None:
    target_procedure = candidate_procedure_id or procedure_id
    if candidate_procedure_id is not None:
        if not _IDENTIFIER_RE.fullmatch(candidate_procedure_id):
            raise ValueError("candidate procedure must be a SQL identifier")
        if candidate_procedure_id == procedure_id:
            raise ValueError("candidate procedure must differ from live procedure")
    retention_days = positive_int_env("PRIVACY_RETENTION_DAYS")
    procedure_sql = render_procedure_sql(
        project_id,
        dataset_id,
        f"{region}.{connection_id}",
        target_procedure,
        timezone,
        max_range_days,
        retention_days,
    )

    require_phase5(project_id, "analytics", "deploy", "full")
    client = bigquery.Client(project=project_id)
    dataset_ref = bigquery.Dataset(f"{project_id}.{dataset_id}")
    dataset_ref.location = region
    dataset_ref.description = "Live federated productivity analytics"
    if os.getenv("ENABLE_CMEK", "false").lower() == "true":
        key = (
            f"projects/{project_id}/locations/{region}/keyRings/"
            f"{required_env('KMS_KEYRING')}/cryptoKeys/"
            f"{required_env('KMS_BIGQUERY_KEY')}"
        )
        dataset_ref.default_encryption_configuration = (
            bigquery.EncryptionConfiguration(kms_key_name=key)
        )
    try:
        existing_dataset = client.get_dataset(dataset_ref.reference)
    except NotFound:
        client.create_dataset(dataset_ref)
    else:
        if existing_dataset.location.lower() != region.lower():
            raise ValueError("existing BigQuery dataset is in a different region")
        if dataset_ref.default_encryption_configuration is not None:
            existing_dataset.default_encryption_configuration = (
                dataset_ref.default_encryption_configuration
            )
            client.update_dataset(
                existing_dataset,
                ["default_encryption_configuration"],
            )

    if candidate_procedure_id is not None:
        # Candidate shadow installs leave the live procedure and views untouched.
        client.query(procedure_sql, location=region).result()
        print(
            "[OK] Isolated candidate analytics procedure created in "
            f"{project_id}.{dataset_id}.{candidate_procedure_id}"
        )
        return

    if snapshot_dir is not None:
        snapshot_routine(client, project_id, dataset_id, procedure_id, snapshot_dir)

    # Unparameterized compatibility views cannot enforce request tenant
    # ownership. Remove them before installing the trusted routine contract.
    client.query(
        f"""
        DROP VIEW IF EXISTS `{project_id}.{dataset_id}.task_summary`;
        DROP VIEW IF EXISTS `{project_id}.{dataset_id}.daily_activity`;
        """,
        location=region,
    ).result()
    client.query(procedure_sql, location=region).result()
    print(
        "[OK] Private activity and task cohort procedure created in "
        f"{project_id}.{dataset_id}"
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidate-procedure")
    parser.add_argument("--snapshot-dir", type=Path)
    parser.add_argument("--rollback-sql", type=Path)
    parser.add_argument("--expected-sha256")
    args = parser.parse_args()
    project_id = required_env("GOOGLE_CLOUD_PROJECT")
    region = required_env("REGION")
    dataset_id = required_env("BIGQUERY_DATASET")
    procedure_id = required_env("BIGQUERY_ANALYTICS_PROCEDURE")
    require_phase5(project_id, "analytics", "deploy", "full")
    if args.rollback_sql is not None:
        if not args.expected_sha256:
            parser.error("--expected-sha256 is required with --rollback-sql")
        rollback_routine(
            project_id, region, dataset_id, procedure_id,
            args.rollback_sql, args.expected_sha256,
        )
        return
    create_analytics_contracts(
        project_id,
        region,
        dataset_id,
        required_env("BIGQUERY_CONNECTION_ID"),
        procedure_id,
        required_env("DEFAULT_TIMEZONE"),
        positive_int_env("ANALYTICS_MAX_RANGE_DAYS"),
        candidate_procedure_id=args.candidate_procedure,
        snapshot_dir=args.snapshot_dir,
    )


if __name__ == "__main__":
    main()
