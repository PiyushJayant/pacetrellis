"""Offline migration records and cursor shared by planning and upgrade tests."""

UPGRADE_BASELINES = (
    (22, "b97975e0fd256e1ececce0c98308f906b2dc22cf00e6be06926f76e041e0abfb"),
    (34, "b11417ebc0dac213f1aec6cb83306281a09149c06e52b7af39718a7369c079da"),
    (38, "3e162b2851ceb5d5b1d65d81b6a2fc9b6123e7e60d1d9e271e9bc09f0fc37243"),
)

# Raw ordered SQL manifests from 6e1d550. Keep these independent of the runner.
LEGACY_BASELINES = (
    (22, "6627cb9d102aa5c03ed695d94fb325a6612478144243084ae10f61e948e16086"),
    (34, "c3d11486d0f0eee1933c303b79a62fc3145015abbe9ac12efdb8a7863c27dffa"),
    (38, "7a0e8c567f8988c412f0a47489002a49c1bd248b4ae6b0a2b7899674383011d7"),
)


class FakeCursor:
    def __init__(self, history: dict[str, str] | None = None, fail_sql: str = ""):
        self.history = history or {}
        self.rows: list[tuple[str, str]] = []
        self.operations: list[str] = []
        self.fail_sql = fail_sql

    def execute(self, operation: str, args=...) -> None:
        normalized = operation.strip()
        self.operations.append(normalized)
        if normalized.startswith("SELECT version, checksum"):
            self.rows = sorted(self.history.items())
        elif normalized.startswith("INSERT INTO schema_migrations"):
            self.history[args[0]] = args[1]
        elif normalized == self.fail_sql:
            raise RuntimeError("simulated migration failure")

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows
