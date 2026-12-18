"""A local record of what each run did, so a batch can be re-run safely.

Records that ended in a final state are skipped next time. "failed" isn't final: the next run
tries again (after checking the portal, so a submission that did go through isn't repeated).
"""

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

FINAL = {"submitted", "already_submitted", "rejected"}


class Ledger:
    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute("""CREATE TABLE IF NOT EXISTS outcomes (
            invoice_number TEXT PRIMARY KEY, status TEXT NOT NULL, confirmation TEXT,
            attempts INTEGER NOT NULL, detail TEXT, updated_at TEXT NOT NULL)""")

    def get(self, invoice_number: str) -> dict | None:
        row = self.db.execute(
            "SELECT status, confirmation, attempts, detail FROM outcomes WHERE invoice_number=?",
            (invoice_number,),
        ).fetchone()
        if row is None:
            return None
        return dict(zip(("status", "confirmation", "attempts", "detail"), row, strict=True))

    def is_final(self, invoice_number: str) -> bool:
        row = self.get(invoice_number)
        return row is not None and row["status"] in FINAL

    def record(
        self,
        invoice_number: str,
        status: str,
        confirmation: str | None,
        attempts: int,
        detail: str | None,
    ) -> None:
        self.db.execute(
            "INSERT INTO outcomes VALUES (?,?,?,?,?,?) ON CONFLICT(invoice_number) DO UPDATE "
            "SET status=excluded.status, confirmation=excluded.confirmation, "
            "attempts=excluded.attempts, detail=excluded.detail, updated_at=excluded.updated_at",
            (
                invoice_number,
                status,
                confirmation,
                attempts,
                detail,
                datetime.now(UTC).isoformat(timespec="seconds"),
            ),
        )
        self.db.commit()
