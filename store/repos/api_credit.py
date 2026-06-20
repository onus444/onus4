"""Metered API credit usage — the durable counter behind the quota guard.

Single responsibility: remember how many credits a metered data source has spent
in the current calendar month, so the source can refuse calls once the free-tier
ceiling is reached and resume automatically when the month rolls over. Holds no
policy (what the budget IS lives in config / the source) — only the count.

Keyed by ``(source, period)`` where ``period`` is ``YYYY-MM``. A new month is a
new row that starts at zero; nothing is ever reset by hand.
"""

from __future__ import annotations

from typing import Optional

from store.db import now_iso


class ApiCreditRepo:
    def __init__(self, db) -> None:
        self._db = db

    def get_used(self, source: str, period: str) -> int:
        """Credits spent by ``source`` in ``period`` (``YYYY-MM``); 0 if none."""
        if not source or not period:
            return 0
        rows = self._db.query(
            "SELECT used FROM api_credit_usage WHERE source = ? AND period = ?",
            (source, period))
        return int(rows[0]["used"]) if rows else 0

    def add_used(self, source: str, period: str, credits: int,
                 remaining: Optional[int] = None) -> int:
        """Add ``credits`` to the running monthly total and return the new total.
        ``remaining`` (when the provider reports it in a response header) is
        stored for observability but never trusted over our own count."""
        if not source or not period or credits is None:
            return self.get_used(source, period)
        self._db.execute(
            "INSERT INTO api_credit_usage (source, period, used, last_remaining, "
            "updated_at) VALUES (?,?,?,?,?) "
            "ON CONFLICT(source, period) DO UPDATE SET "
            "used = api_credit_usage.used + excluded.used, "
            "last_remaining = COALESCE(excluded.last_remaining, "
            "api_credit_usage.last_remaining), "
            "updated_at = excluded.updated_at",
            (source, period, int(credits), remaining, now_iso()))
        return self.get_used(source, period)

    def snapshot(self, source: str, period: str) -> dict:
        """``{source, period, used, last_remaining, updated_at}`` for the
        dashboard's data-source panel; zeros when the month has no row yet."""
        rows = self._db.query(
            "SELECT * FROM api_credit_usage WHERE source = ? AND period = ?",
            (source, period))
        if not rows:
            return {"source": source, "period": period, "used": 0,
                    "last_remaining": None, "updated_at": None}
        return dict(rows[0])
