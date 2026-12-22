from pathlib import Path

import pytest

from setup import verify_environment
from setup.migration_runner import discover_migrations, migration_manifest_sha256, plan_migrations


def test_merged_runtime_history_is_immutable():
    migrations = discover_migrations(Path("setup"))
    # Merged master at 15eb059, including the original runtime and grants.
    assert migration_manifest_sha256(migrations[:34]) == (
        "a0611e7737ff03082ba6004868e6e268b8b2f163a8a0799196830057cf991517"
    )
    # Digest of the 22 raw, unrendered migrations at a6ac79e (merged PR #1).
    assert migration_manifest_sha256(migrations[:22]) == (
        "a37f6777ab0e555ae2a632292ec7dd14b8eaece121c71239eb076d96f1b48709"
    )


@pytest.mark.parametrize("name", ["0002_duplicate.sql", "0004_gap.sql", "bad.sql", "0003_.sql"])
def test_migration_inventory_refuses_unordered_or_unrecognized_sql(tmp_path, name):
    (tmp_path / "alloydb_schema.sql").touch()
    folder = tmp_path / "migrations"
    folder.mkdir()
    (folder / "0002_first.sql").touch()
    (folder / name).touch()
    with pytest.raises(ValueError, match="expected migration"):
        discover_migrations(tmp_path)


def test_migration_runner_rejects_missing_history_even_when_checksums_match():
    migrations = discover_migrations(Path("setup"))[:3]

    class Cursor:
        def execute(self, *args):
            pass

        def fetchall(self):
            return [(item.version, item.checksum) for item in migrations[::2]]

    with pytest.raises(RuntimeError, match="gap"):
        plan_migrations(Cursor(), migrations)


def test_offline_pin_check_includes_nested_requirements_and_missing_extras(tmp_path, monkeypatch):
    (tmp_path / "requirements-dev.txt").write_text("-r runtime.txt\n# tooling\ntool==2\n")
    (tmp_path / "runtime.txt").write_text("sdk[extra]==1.2\nother==1\n")

    def installed(name):
        if name == "other":
            raise verify_environment.metadata.PackageNotFoundError(name)
        return {"tool": "2", "sdk": "1.1"}[name]

    monkeypatch.setattr(verify_environment.metadata, "version", installed)
    assert verify_environment.verify(tmp_path) == [
        "runtime.txt: expected sdk[extra]==1.2, found 1.1",
        "runtime.txt: expected other==1, found missing",
    ]
