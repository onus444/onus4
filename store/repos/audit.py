"""Audit bookkeeping: the self-audit cycle history (one row per audit run) and
the audited-markets ledger the sampler reads to deprioritize recently-checked
markets. One bounded context — the auditor's own run record."""

from __future__ import annotations

import time

from store.db import now_iso


class AuditRepo:
    def __init__(self, db) -> None:
        self._db = db

    def get_audit_history(self, limit: int = 50) -> list[dict]:
        rows = self._db.query(
            "SELECT * FROM audit_history ORDER BY audit_id DESC LIMIT ?",
            (int(max(1, limit)),))
        return [dict(r) for r in rows]

    def record_audit_start(self) -> int:
        """Open an audit-history row at cycle start; returns its audit_id so the
        cycle can complete (or error) the same row."""
        with self._db.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO audit_history (started_at) VALUES (?)", (now_iso(),))
            return int(cur.lastrowid)

    def record_audit_complete(self, audit_id: int, sample_size: int = 0,
                              new_suggestions: int = 0, resurfaced: int = 0,
                              obsoleted: int = 0, error: str = "") -> None:
        self._db.execute(
            "UPDATE audit_history SET completed_at=?, sample_size=?, "
            "new_suggestions=?, resurfaced=?, obsoleted=?, error=? "
            "WHERE audit_id=?",
            (now_iso(), int(sample_size), int(new_suggestions), int(resurfaced),
             int(obsoleted), str(error)[:500], int(audit_id)))

    def record_audited_markets(self, market_ids) -> None:
        """Stamp markets as audited 'now' so the sampler can deprioritize them
        for the next 24h."""
        now = time.time()
        ids = [str(m) for m in (market_ids or []) if m]
        if not ids:
            return
        with self._db.transaction() as conn:
            conn.executemany(
                "INSERT INTO audited_markets (market_id, audited_at_epoch) "
                "VALUES (?,?)", [(m, now) for m in ids])

    def recently_audited_market_ids(self, hours: float = 24.0) -> set:
        cutoff = time.time() - hours * 3600.0
        rows = self._db.query(
            "SELECT DISTINCT market_id FROM audited_markets "
            "WHERE audited_at_epoch >= ?", (cutoff,))
        return {r["market_id"] for r in rows}
