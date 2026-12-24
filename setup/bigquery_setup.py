"""Create versioned BigQuery analytics contracts over AlloyDB federation."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from google.api_core.exceptions import NotFound
from google.cloud import bigquery

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from productivity_intelligence.config_values import boolean  # noqa: E402
from setup.cloud_guard import require_cloud_approval  # noqa: E402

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
    if (
        not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", project_id)
        or not re.fullmatch(r"(?:[a-z0-9-]+\.)?[A-Za-z0-9_]+", connection_id)
        or not re.fullmatch(r"[A-Za-z0-9_]+", dataset_id)
    ):
        raise ValueError("invalid reporting resource identifier")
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


_SIGNATURE = (
    ("p_start_date", "DATE"), ("p_end_date", "DATE"), ("p_grain", "STRING"),
    ("p_tenant_id", "STRING"), ("p_subject_id", "STRING"),
)


@dataclass(frozen=True)
class Release:
    target: str
    region: str
    live_sql: str
    directory: Path
    run_id: str = field(default_factory=lambda: uuid4().hex)

    @property
    def shadow(self) -> str:
        return f"{self.target}_shadow_{self.run_id}"

    @property
    def header(self) -> str:
        return self.live_sql[:self.live_sql.index("BEGIN")]

    @property
    def shadow_sql(self) -> str:
        return self.live_sql.replace(self.target, self.shadow, 1).replace(
            "CREATE OR REPLACE PROCEDURE", "CREATE PROCEDURE", 1
        )

    def manifest(self, prior: str | None) -> str:
        # Bind both directions, the intended target, and the isolated shadow to one review.
        metadata = {
            "run_id": self.run_id,
            "target": self.target,
            "region": self.region,
            "ddl_sha256": routine_checksum(prior) if prior else None,
            "shadow": self.shadow,
            "candidate_ddl_sha256": routine_checksum(self.live_sql),
        }
        return json.dumps(metadata, indent=2, sort_keys=True) + "\n"

    def validate_prior(self, sql: str) -> None:
        if _UNSCOPED_VIEW_RE.search(sql):
            raise ValueError("refusing to restore an unscoped view")
        if not sql.startswith(self.header + "BEGIN") or not sql.rstrip().endswith("END"):
            raise ValueError("prior routine target, signature or body does not match")
        if not all(check in sql for check in (
            "p_tenant_id", "p_subject_id", "e.tenant_id = '%s'::uuid",
            "e.subject_id = '%s'::uuid", "public.reporting_actor_active(",
        )):
            raise ValueError("unsupported prior reporting scope")

    def read(self, client: bigquery.Client, *, shadow: bool = False) -> str | None:
        target = self.shadow if shadow else self.target
        try:
            routine = client.get_routine(target)
        except NotFound:
            return None
        if (routine.type_ != "PROCEDURE" or
                f"{routine.project}.{routine.dataset_id}.{routine.routine_id}" != target):
            raise ValueError("reporting routine identity mismatch")
        signature = []
        for arg in routine.arguments or []:
            if arg.mode not in (None, "IN"):
                raise ValueError("unsupported reporting argument mode")
            kind = arg.data_type.type_kind
            signature.append((arg.name, getattr(kind, "name", str(kind))))
        if tuple(signature) != _SIGNATURE:
            raise ValueError("incompatible reporting client signature")
        # Compare both routines under the same canonical live header.
        sql = self.header + (routine.body or "").strip() + "\n"
        self.validate_prior(sql)
        return sql

    def approved_prior(self) -> tuple[Release, str | None]:
        approval = required_env("ANALYTICS_APPROVAL_SHA256")
        metadata_path = self.directory / "prior.json"
        sql_path = self.directory / "prior.sql"
        for path in (metadata_path, sql_path):
            if path.is_symlink() or (path.exists() and not path.is_file()):
                raise ValueError("snapshot files must be regular files without symlinks")
        metadata = metadata_path.read_bytes()
        if hashlib.sha256(metadata).hexdigest() != approval:
            raise ValueError("analytics approval checksum mismatch")
        # The reviewed identity travels with the bundle across protected runners.
        fields = json.loads(metadata)
        run_id = fields.get("run_id") if isinstance(fields, dict) else None
        if not isinstance(run_id, str) or not re.fullmatch("[0-9a-f]{32}", run_id):
            raise ValueError("invalid reporting run ID")
        release = replace(self, run_id=run_id)
        prior = sql_path.read_bytes().decode("utf-8") if sql_path.exists() else None
        if prior is not None:
            self.validate_prior(prior)
        if metadata != release.manifest(prior).encode("utf-8"):
            raise ValueError("prior or candidate checksum, target or region mismatch")
        return release, prior

    def install_shadow(self, client: bigquery.Client) -> None:
        prior = self.read(client)
        if self.read(client, shadow=True) is not None:
            raise ValueError("refusing to replace an existing shadow")
        self.directory.mkdir(mode=0o700, exist_ok=False)
        if prior is not None:
            (self.directory / "prior.sql").write_bytes(prior.encode("utf-8"))
        # Keep the prior DDL even if candidate installation or verification is interrupted.
        client.query(self.shadow_sql, location=self.region).result()
        if self.read(client, shadow=True) != self.live_sql or self.read(client) != prior:
            raise ValueError("shadow readback failed or live routine drifted")
        manifest = self.manifest(prior)
        (self.directory / "prior.json").write_bytes(manifest.encode("utf-8"))
        print(f"[OK] Shadow {self.shadow} verified. Review SHA-256 {routine_checksum(manifest)}")

    def switch(self, client: bigquery.Client, prior: str | None, operation: str) -> None:
        after: str | None
        if operation == "promote":
            if self.read(client, shadow=True) != self.live_sql:
                raise ValueError("reviewed shadow is missing or changed")
            before, after = prior, self.live_sql
        else:
            before, after = self.live_sql, prior
        current = self.read(client)
        if current not in (before, after):
            raise ValueError("live routine drifted from the approved versions")
        if operation == "promote":
            project_dataset = self.target.rsplit(".", 1)[0]
            client.query(
                f"DROP VIEW IF EXISTS `{project_dataset}.task_summary`;\n"
                f"DROP VIEW IF EXISTS `{project_dataset}.daily_activity`;",
                location=self.region,
            ).result()
        if current != after:
            sql = after or f"DROP PROCEDURE `{self.target}`"
            if before is None:
                sql = sql.replace("CREATE OR REPLACE PROCEDURE", "CREATE PROCEDURE", 1)
            client.query(sql, location=self.region).result()
        if self.read(client) != after:
            raise ValueError("live routine readback failed. Retain the reviewed rollback bundle")
        print(f"[OK] Verified reporting {operation} for {self.target}")


def _ensure_dataset(client: bigquery.Client, project_id: str, dataset_id: str, region: str) -> None:
    dataset_ref = bigquery.Dataset(f"{project_id}.{dataset_id}")
    dataset_ref.location = region
    dataset_ref.description = "Live federated productivity analytics"
    if boolean("ENABLE_CMEK", os.getenv("ENABLE_CMEK", "false")):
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
            if existing_dataset.default_encryption_configuration != (
                dataset_ref.default_encryption_configuration
            ):
                raise ValueError("reconcile dataset CMEK separately before installing a shadow")


def _release(
    project_id: str,
    region: str,
    dataset_id: str,
    connection_id: str,
    procedure_id: str,
    timezone: str,
    max_range_days: int,
) -> Release:
    sql = render_procedure_sql(
        project_id, dataset_id, f"{region}.{connection_id}", procedure_id,
        timezone, max_range_days, positive_int_env("PRIVACY_RETENTION_DAYS"),
    ).rstrip() + "\n"
    directory = Path(required_env("ANALYTICS_SNAPSHOT_DIR"))
    if (
        not directory.is_absolute()
        or any(path.is_symlink() for path in (directory, *directory.parents))
        or directory.resolve().is_relative_to(Path(__file__).resolve().parents[1])
    ):
        raise ValueError("analytics snapshot requires an absolute path outside the repository")
    return Release(f"{project_id}.{dataset_id}.{procedure_id}", region, sql, directory.resolve())


def create_analytics_contracts(
    project_id: str,
    region: str,
    dataset_id: str,
    connection_id: str,
    procedure_id: str,
    timezone: str,
    max_range_days: int,
) -> None:
    require_cloud_approval(project_id, "analytics", "deploy", "full")
    release = _release(
        project_id, region, dataset_id, connection_id, procedure_id, timezone, max_range_days,
    )
    operation = required_env("ANALYTICS_OPERATION")
    if operation not in ("shadow", "promote", "rollback"):
        raise ValueError("unsupported analytics operation")
    if os.getenv("CLOUD_APPROVED_ACTION") != "analytics" and operation != "promote":
        raise ValueError("deploy and full require promotion of a reviewed shadow")
    if operation == "shadow":
        if release.directory.exists():
            raise ValueError("a fresh snapshot directory is required")
        client = bigquery.Client(project=project_id)
        _ensure_dataset(client, project_id, dataset_id, region)
        release.install_shadow(client)
    else:
        release, prior = release.approved_prior()
        client = bigquery.Client(project=project_id)
        release.switch(client, prior, operation)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--preflight-promotion", action="store_true")
    args = parser.parse_args()
    project_id = required_env("GOOGLE_CLOUD_PROJECT")
    if not args.preflight_promotion:
        require_cloud_approval(project_id, "analytics", "deploy", "full")
    parameters = (
        project_id,
        required_env("REGION"),
        required_env("BIGQUERY_DATASET"),
        required_env("BIGQUERY_CONNECTION_ID"),
        required_env("BIGQUERY_ANALYTICS_PROCEDURE"),
        required_env("DEFAULT_TIMEZONE"),
        positive_int_env("ANALYTICS_MAX_RANGE_DAYS"),
    )
    if args.preflight_promotion:
        if required_env("ANALYTICS_OPERATION") != "promote":
            raise ValueError("deploy and full require promotion of a reviewed shadow")
        _release(*parameters).approved_prior()
        return
    create_analytics_contracts(*parameters)


if __name__ == "__main__":
    main()
