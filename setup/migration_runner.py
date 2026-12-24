"""Ordered, checksummed and idempotent PostgreSQL migration runner."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

# Verify the packaged templates before substitution, including on an empty database.
REVIEWED_COUNT = 38
REVIEWED_MANIFEST_SHA256 = "7a0e8c567f8988c412f0a47489002a49c1bd248b4ae6b0a2b7899674383011d7"

# Accept installed checksums only for these exact pairs of templates with
# identical SQL and edited comments. Discovery still checks every source byte.
_COMMENT_ONLY_UPDATES = {
    "0001_baseline": (
        "2689293b8b92bca0c0d15b095c0b966fb8fbee9fec6b3059dd4cb9745436deef",
        "597695114fae379bc6b7f77054cd36e3cf9d1bf93fad0da1d7289a3a8f6ff132",
    ),
    "0004_federation_guardrails": (
        "58ea2d8f9f85dd3b530c93669a9e49f0eb669753bfc625b995c3063f68e2c05b",
        "49f89aafd48188bc7503e9db2d2f9bd769d99d4c344c76ba49c8884ce18c2e47",
    ),
}

LEGACY_SCHEMA_MARKERS = frozenset(
    {
        "001_deployment_readiness",
        "002_task_deadlines",
        "003_activity_ledger",
        "004_identity_and_tenant_ownership",
    }
)


class Cursor(Protocol):
    def execute(self, operation: str, args=...) -> None: ...
    def fetchone(self): ...
    def fetchall(self): ...


@dataclass(frozen=True)
class Migration:
    version: str
    path: Path
    sql: str
    checksum: str


@dataclass(frozen=True)
class MigrationPlan:
    known: tuple[str, ...]
    applied: tuple[str, ...]
    pending: tuple[str, ...]
    manifest_sha256: str

    def evidence(self, newly_applied: list[str] | None = None) -> dict[str, object]:
        return {
            "schema_version": 1,
            "evidence_type": "database_migration",
            "generated_at": datetime.now(UTC).isoformat(),
            "manifest_sha256": self.manifest_sha256,
            "known_versions": list(self.known),
            "previously_applied_versions": list(self.applied),
            "pending_versions": list(self.pending),
            "newly_applied_versions": newly_applied or [],
            "verified": not self.pending or set(self.pending) == set(newly_applied or []),
        }


def bind_note_endpoint(sql: str) -> str:
    """Bind the reviewed templates to AlloyDB's multimodal text endpoint before rendering."""
    return sql.replace(
        "google_ml.embedding('__EMBEDDING_MODEL__',",
        "google_ml.text_embedding('__EMBEDDING_MODEL__',",
    ).replace(
        "GRANT EXECUTE ON FUNCTION google_ml.embedding TO productivity_app",
        "GRANT EXECUTE ON FUNCTION google_ml.text_embedding TO productivity_app",
    )


def discover_migrations(base_dir: Path) -> list[Migration]:
    """Verify the released templates and accept only a consecutive suffix."""
    paths = [base_dir / "alloydb_schema.sql"]
    paths.extend(sorted((base_dir / "migrations").glob("*.sql")))
    migrations: list[Migration] = []
    for index, path in enumerate(paths, start=1):
        if not path.is_file():
            raise FileNotFoundError(path)
        if index > 1 and (
            not path.stem.startswith(f"{index:04d}_") or len(path.stem) <= 5
        ):
            raise ValueError(f"expected migration {index:04d}_<name>.sql, found {path.name}")
        sql = path.read_text(encoding="utf-8")
        version = "0001_baseline" if index == 1 else path.stem
        migrations.append(
            Migration(
                version=version,
                path=path,
                sql=sql,
                checksum=hashlib.sha256(sql.encode()).hexdigest(),
            )
        )
    if migration_manifest_sha256(migrations[:REVIEWED_COUNT]) != REVIEWED_MANIFEST_SHA256:
        raise ValueError(f"migration history through {REVIEWED_COUNT:04d} is incomplete or changed")
    return migrations


def ensure_history(cursor: Cursor) -> None:
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
          version TEXT PRIMARY KEY,
          checksum TEXT,
          applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    cursor.execute(
        "ALTER TABLE schema_migrations ADD COLUMN IF NOT EXISTS checksum TEXT"
    )


def migration_manifest_sha256(migrations: list[Migration]) -> str:
    """Fingerprint the ordered version/checksum contract, independent of paths."""
    manifest = [{"version": item.version, "checksum": item.checksum} for item in migrations]
    return hashlib.sha256(
        json.dumps(manifest, separators=(",", ":"), sort_keys=True).encode()
    ).hexdigest()


def plan_migrations(cursor: Cursor, migrations: list[Migration]) -> MigrationPlan:
    """Validate immutable history and return a deterministic deployment plan."""
    ensure_history(cursor)
    cursor.execute("SELECT version, checksum FROM schema_migrations ORDER BY version")
    rows = cursor.fetchall()
    applied = dict(rows)
    known = {item.version: item.checksum for item in migrations}
    unknown = sorted(set(applied) - set(known) - LEGACY_SCHEMA_MARKERS)
    if unknown:
        raise RuntimeError(
            "database migration history is newer than this image: " + ", ".join(unknown)
        )
    for version, checksum in applied.items():
        if version in LEGACY_SCHEMA_MARKERS:
            continue
        expected = known[version]
        if checksum != expected and _COMMENT_ONLY_UPDATES.get(version) != (checksum, expected):
            raise RuntimeError(f"migration {version} changed after application")
    applied_versions = tuple(version for version in known if version in applied)
    if applied_versions != tuple(known)[:len(applied_versions)]:
        raise RuntimeError("database migration history has a gap")
    return MigrationPlan(
        known=tuple(item.version for item in migrations),
        applied=applied_versions,
        pending=tuple(item.version for item in migrations if item.version not in applied),
        manifest_sha256=migration_manifest_sha256(migrations),
    )


def apply_migrations(cursor: Cursor, migrations: list[Migration]) -> list[str]:
    """Apply pending migrations and reject modified migration history."""
    cursor.execute("SELECT pg_advisory_lock(hashtext('productivity_schema_migrations'))")
    try:
        plan = plan_migrations(cursor, migrations)
        completed: list[str] = []
        for migration in migrations:
            if migration.version not in plan.pending:
                continue
            cursor.execute("BEGIN")
            try:
                cursor.execute(migration.sql)
                cursor.execute(
                    "INSERT INTO schema_migrations(version, checksum) VALUES (%s, %s)",
                    (migration.version, migration.checksum),
                )
                cursor.execute("COMMIT")
            except Exception:
                cursor.execute("ROLLBACK")
                raise
            completed.append(migration.version)
        return completed
    finally:
        cursor.execute(
            "SELECT pg_advisory_unlock(hashtext('productivity_schema_migrations'))"
        )
