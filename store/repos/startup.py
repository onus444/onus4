"""Startup-ritual + portfolio persistence: each deliberate wake-up sequence
(a StartupAuditRecord), the capability snapshots that let deltas be computed
across runs, and portfolio rotations (follow/unfollow churn events). The repo
stays ignorant of what a ritual *means* — it persists duck-typed records and
plain dicts. One bounded context — the lifecycle journal."""

from __future__ import annotations

import json
import sqlite3
from typing import Optional

from store.db import now_iso


class StartupRepo:
    def __init__(self, db) -> None:
        self._db = db

    def save_startup_audit(self, record) -> int:
        """Persist a StartupAuditRecord (duck-typed). Returns the new startup_id
        and stamps it on the record so the caller can associate
        snapshots/decisions with it."""
        with self._db.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO startup_audits "
                "(started_at, completed_at, duration_seconds, "
                "step_1_capabilities_json, step_2_data_sources_json, "
                "step_3_portfolio_json, step_4_decisions_json, "
                "step_5_audit_prime_json, process_pid, notes, "
                "step_3b_settlement_json) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (getattr(record, "started_at", "") or now_iso(),
                 getattr(record, "completed_at", None),
                 getattr(record, "duration_seconds", None),
                 json.dumps(getattr(record, "step_1_capabilities", {}) or {},
                            default=str),
                 json.dumps(getattr(record, "step_2_data_sources", {}) or {},
                            default=str),
                 json.dumps(getattr(record, "step_3_portfolio", {}) or {},
                            default=str),
                 json.dumps(getattr(record, "step_4_decisions", {}) or {},
                            default=str),
                 json.dumps(getattr(record, "step_5_audit_prime", {}) or {},
                            default=str),
                 getattr(record, "process_pid", None),
                 getattr(record, "notes", "") or "",
                 json.dumps(getattr(record, "step_3b_settlement", {}) or {},
                            default=str)))
            startup_id = int(cur.lastrowid)
        try:
            record.startup_id = startup_id
        except Exception:  # noqa: BLE001 — record may be read-only; best-effort
            pass
        return startup_id

    @staticmethod
    def _startup_audit_row(r: sqlite3.Row) -> dict:
        d = dict(r)
        for raw, key in (("step_1_capabilities_json", "step_1_capabilities"),
                         ("step_2_data_sources_json", "step_2_data_sources"),
                         ("step_3_portfolio_json", "step_3_portfolio"),
                         ("step_3b_settlement_json", "step_3b_settlement"),
                         ("step_4_decisions_json", "step_4_decisions"),
                         ("step_5_audit_prime_json", "step_5_audit_prime")):
            try:
                d[key] = json.loads(d.get(raw) or "{}")
            except (json.JSONDecodeError, ValueError):
                d[key] = {}
        return d

    def get_startup_audits(self, limit: int = 50) -> list[dict]:
        """Every startup ritual the bot has run, newest first."""
        rows = self._db.query(
            "SELECT * FROM startup_audits ORDER BY startup_id DESC LIMIT ?",
            (int(max(1, limit)),))
        return [self._startup_audit_row(r) for r in rows]

    def get_startup_audit(self, startup_id: int) -> Optional[dict]:
        rows = self._db.query(
            "SELECT * FROM startup_audits WHERE startup_id=? LIMIT 1",
            (int(startup_id),))
        return self._startup_audit_row(rows[0]) if rows else None

    def get_latest_startup_audit(self) -> Optional[dict]:
        rows = self._db.query(
            "SELECT * FROM startup_audits ORDER BY startup_id DESC LIMIT 1")
        return self._startup_audit_row(rows[0]) if rows else None

    def save_capability_snapshot(self, snapshot: dict,
                                 associated_startup_id: Optional[int] = None,
                                 associated_shutdown_id: Optional[int] = None
                                 ) -> int:
        with self._db.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO capability_snapshots "
                "(taken_at, snapshot_json, associated_startup_id, "
                "associated_shutdown_id) VALUES (?,?,?,?)",
                (now_iso(), json.dumps(snapshot or {}, default=str),
                 associated_startup_id, associated_shutdown_id))
            return int(cur.lastrowid)

    def get_last_shutdown_capability_snapshot(self) -> Optional[dict]:
        """The most recent capability snapshot, whatever stamped it. The startup
        census diffs against this to find deltas — None on the very first run."""
        rows = self._db.query(
            "SELECT snapshot_json FROM capability_snapshots "
            "ORDER BY snapshot_id DESC LIMIT 1")
        if not rows:
            return None
        try:
            return json.loads(rows[0]["snapshot_json"] or "{}")
        except (json.JSONDecodeError, ValueError):
            return None

    def record_portfolio_rotation(self, niche: str,
                                  dropped_market_id: Optional[str],
                                  dropped_market_score: Optional[float],
                                  added_market_id: Optional[str],
                                  added_market_score: Optional[float],
                                  rationale: str = "",
                                  origin: str = "mid_session") -> int:
        with self._db.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO portfolio_rotations "
                "(occurred_at, niche, dropped_market_id, dropped_market_score, "
                "added_market_id, added_market_score, rationale, origin) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (now_iso(), niche, dropped_market_id, dropped_market_score,
                 added_market_id, added_market_score, str(rationale)[:500],
                 origin))
            return int(cur.lastrowid)

    def get_portfolio_rotations(self, niche: Optional[str] = None,
                                limit: int = 100) -> list[dict]:
        sql = "SELECT * FROM portfolio_rotations"
        params: list = []
        if niche:
            sql += " WHERE niche=?"
            params.append(niche)
        sql += " ORDER BY occurred_at DESC, rotation_id DESC LIMIT ?"
        params.append(int(max(1, limit)))
        return [dict(r) for r in self._db.query(sql, tuple(params))]
