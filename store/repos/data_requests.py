"""Data-acquisition requests: human-fulfilled pending requests (the AI asked an
operator to wire up a source) and the AI's own data-request usefulness log."""

from __future__ import annotations

import json

from store.db import now_iso


class DataRequestsRepo:
    def __init__(self, db) -> None:
        self._db = db

    def record_pending_data_request(self, market_id: str, data_source: str,
                                    description: str, niche: str = "") -> None:
        """Persist that the AI asked a human to acquire ``data_source`` for this
        market. De-duplicated on (market_id, data_source) while still pending."""
        existing = self._db.query(
            "SELECT id FROM pending_data_requests WHERE market_id=? AND "
            "data_source=? AND status='pending' LIMIT 1",
            (market_id, data_source))
        if existing:
            return
        self._db.execute(
            "INSERT INTO pending_data_requests "
            "(market_id, niche, data_source, description, status, created_at) "
            "VALUES (?,?,?,?,'pending',?)",
            (market_id, niche, data_source, str(description)[:500], now_iso()))

    def get_pending_data_requests(self) -> list[dict]:
        """All still-pending data requests for the orchestrator to re-check."""
        rows = self._db.query(
            "SELECT * FROM pending_data_requests WHERE status='pending' "
            "ORDER BY created_at")
        return [dict(r) for r in rows]

    def mark_data_request_fulfilled(self, data_source: str) -> list[dict]:
        """Mark every pending request for ``data_source`` fulfilled; return the
        rows that were just fulfilled (so the caller can re-predict them)."""
        rows = self._db.query(
            "SELECT * FROM pending_data_requests WHERE status='pending' AND "
            "data_source=?", (data_source,))
        self._db.execute(
            "UPDATE pending_data_requests SET status='fulfilled', fulfilled_at=? "
            "WHERE status='pending' AND data_source=?", (now_iso(), data_source))
        return [dict(r) for r in rows]

    def record_ai_data_request(self, niche: str, market_id: str, source: str,
                               request_type: str, params: dict,
                               was_useful: bool, delta_prob: float) -> None:
        """Track what data the AI requested and whether it moved the number."""
        self._db.execute(
            "INSERT INTO ai_data_requests "
            "(niche, market_id, source_name, request_type, request_params_json, "
            "was_useful, delta_prob, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (niche, market_id, source, request_type,
             json.dumps(params, default=str), int(was_useful), delta_prob,
             now_iso()))

    def get_useful_data_patterns(self, niche: str) -> list[dict]:
        """Data-request patterns that were historically useful, ranked by how
        often they helped and how much they moved predictions."""
        rows = self._db.query(
            "SELECT source_name, request_type, COUNT(*) AS n, "
            "SUM(was_useful) AS useful, AVG(ABS(delta_prob)) AS avg_delta "
            "FROM ai_data_requests WHERE niche=? "
            "GROUP BY source_name, request_type "
            "ORDER BY useful DESC, avg_delta DESC", (niche,))
        out = []
        for r in rows:
            n = r["n"] or 0
            useful = r["useful"] or 0
            out.append({
                "source_name": r["source_name"],
                "request_type": r["request_type"],
                "n": n,
                "useful": useful,
                "useful_rate": (useful / n) if n else 0.0,
                "avg_abs_delta": round(r["avg_delta"] or 0.0, 4),
            })
        return out
