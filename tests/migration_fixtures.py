"""Offline migration records and cursor shared by planning and upgrade tests."""

UPGRADE_BASELINES = (
    (22, "b97975e0fd256e1ececce0c98308f906b2dc22cf00e6be06926f76e041e0abfb"),
    (34, "b11417ebc0dac213f1aec6cb83306281a09149c06e52b7af39718a7369c079da"),
    (38, "3e162b2851ceb5d5b1d65d81b6a2fc9b6123e7e60d1d9e271e9bc09f0fc37243"),
    (39, "f68da1ddb13ced5cfbaf0224adc4b3c96c06a491853d7b0aa3d04d3fed357a8f"),
    (40, "f1e92b442979005f6a9de21a4e4230b056194392f33af6105562cfbfd8a1ccf4"),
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
