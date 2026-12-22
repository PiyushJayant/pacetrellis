"""Offline migration records and cursor shared by planning and upgrade tests."""

# Independent release records for a6ac79e, 15eb059 and e50cfcd, respectively.
MERGED_BASELINES = (
    (22, "a37f6777ab0e555ae2a632292ec7dd14b8eaece121c71239eb076d96f1b48709"),
    (34, "a0611e7737ff03082ba6004868e6e268b8b2f163a8a0799196830057cf991517"),
    (38, "8dab73cb2d8d1f7b1718bc0a86fc2f3f3feafbca68ce60dfbbff69f9e791b428"),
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
