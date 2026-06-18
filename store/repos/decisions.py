"""Decisions: definitive, immutable point-in-time calls on a market (distinct
from rolling predictions). Snapshots are never updated, only superseded; the
settlement poller fills in the resolution fields (correct / brier / log-loss).
One bounded context — the track record."""

from __future__ import annotations

import json
import math
import sqlite3
from typing import Optional

from store.db import now_iso


class DecisionsRepo:
    def __init__(self, db) -> None:
        self._db = db

    def record_decision(
        self, market_id: str, niche: str, direction: str, probability: float,
        confidence: float, confidence_components: Optional[dict] = None,
        quant_prob: Optional[float] = None, quant_model: Optional[str] = None,
        ai_adjusted_prob: Optional[float] = None,
        ai_confidence: Optional[float] = None, ai_reasoning: Optional[str] = None,
        evidence_used: Optional[list] = None,
        web_search_calls: Optional[list] = None,
        data_wishlist: Optional[list] = None,
        market_state: Optional[dict] = None,
        origin: str = "scheduled",
        data_sources_consulted: Optional[list] = None,
        summary: Optional[str] = None,
        key_points: Optional[list] = None,
        quant_flags: Optional[list] = None,
    ) -> int:
        """Insert an immutable decision snapshot; returns its decision_id.

        ``origin`` records what triggered the snapshot ('startup_ritual' |
        'scheduled' | 'rotation_trigger' | 'auditor_trigger' | 'manual').
        ``data_sources_consulted`` is the list of canonical ``CanonicalMeta``
        dicts for the normalizers the quant model consulted."""
        with self._db.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO market_decisions "
                "(market_id, niche, decided_at, direction, probability, "
                "confidence, confidence_components_json, quant_prob, quant_model, "
                "ai_adjusted_prob, ai_confidence, ai_reasoning, evidence_used_json, "
                "web_search_calls_json, data_wishlist_json, "
                "market_state_at_decision_json, origin, "
                "data_sources_consulted_json, summary, key_points_json, "
                "quant_flags_json) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (market_id, niche, now_iso(), direction, float(probability),
                 float(confidence),
                 json.dumps(confidence_components or {}, default=str),
                 quant_prob, quant_model, ai_adjusted_prob, ai_confidence,
                 ai_reasoning, json.dumps(list(evidence_used or []), default=str),
                 json.dumps(list(web_search_calls or []), default=str),
                 json.dumps(list(data_wishlist or []), default=str),
                 json.dumps(market_state or {}, default=str),
                 str(origin or "scheduled"),
                 json.dumps(list(data_sources_consulted or []), default=str),
                 summary or "",
                 json.dumps(list(key_points or []), default=str),
                 json.dumps(list(quant_flags or []), default=str)))
            return int(cur.lastrowid)

    def get_decisions_for_market(self, market_id: str) -> list[dict]:
        """All decisions ever committed for a market, newest first."""
        rows = self._db.query(
            "SELECT * FROM market_decisions WHERE market_id=? "
            "ORDER BY decided_at DESC, decision_id DESC", (market_id,))
        return [self._decision_row(r) for r in rows]

    def get_latest_decision(self, market_id: str) -> Optional[dict]:
        rows = self._db.query(
            "SELECT * FROM market_decisions WHERE market_id=? "
            "ORDER BY decided_at DESC, decision_id DESC LIMIT 1", (market_id,))
        return self._decision_row(rows[0]) if rows else None

    def resolve_decisions(self, market_id: str, outcome_yes: bool) -> list[dict]:
        """Fill the resolution fields of EVERY not-yet-resolved decision on this
        market (so the whole history joins the track record). Returns the rows
        just resolved (for the settlement embed)."""
        outcome = 1.0 if outcome_yes else 0.0
        resolved_outcome = "YES" if outcome_yes else "NO"
        with self._db.transaction() as conn:
            rows = conn.execute(
                "SELECT decision_id, direction, probability FROM market_decisions "
                "WHERE market_id=? AND resolved_at IS NULL", (market_id,)
            ).fetchall()
            out = []
            now = now_iso()
            for r in rows:
                p = min(max(float(r["probability"]), 1e-6), 1 - 1e-6)
                brier = (p - outcome) ** 2
                log_loss = -(outcome * math.log(p) + (1 - outcome) * math.log(1 - p))
                correct = 1 if (str(r["direction"]).upper() == resolved_outcome) else 0
                conn.execute(
                    "UPDATE market_decisions SET resolved_at=?, resolved_outcome=?, "
                    "correct=?, brier_contribution=?, log_loss_contribution=? "
                    "WHERE decision_id=?",
                    (now, resolved_outcome, correct, round(brier, 6),
                     round(log_loss, 6), r["decision_id"]))
                out.append({"decision_id": r["decision_id"],
                            "direction": r["direction"],
                            "probability": r["probability"],
                            "resolved_outcome": resolved_outcome,
                            "correct": bool(correct),
                            "brier_contribution": round(brier, 6)})
        return out

    def get_resolved_decisions(self, niche: Optional[str] = None,
                               limit: int = 500) -> list[dict]:
        """Resolved decisions joined to their market title + raw market_type,
        newest-resolved first. Powers the track-record page and the auditor's
        H6 (decision-quality drift)."""
        sql = ("SELECT md.*, d.title, d.metadata_json FROM market_decisions md "
               "LEFT JOIN discovered_markets d ON d.market_id = md.market_id "
               "WHERE md.resolved_at IS NOT NULL")
        params: list = []
        if niche:
            sql += " AND md.niche=?"
            params.append(niche)
        sql += " ORDER BY md.resolved_at DESC LIMIT ?"
        params.append(int(max(1, limit)))
        out = []
        for r in self._db.query(sql, tuple(params)):
            d = self._decision_row(r)
            try:
                meta = json.loads(r["metadata_json"] or "{}")
            except (json.JSONDecodeError, ValueError):
                meta = {}
            d["title"] = r["title"]
            d["market_type"] = str(meta.get("market_type")
                                   or meta.get("match_type") or "unknown")
            out.append(d)
        return out

    def get_recent_decisions(self, niche: Optional[str] = None,
                             since_iso: Optional[str] = None,
                             limit: int = 2000) -> list[dict]:
        """Recent decisions (resolved or not), newest first. Powers the
        auditor's H9 data-source-degradation heuristic. ``since_iso`` is a plain
        string comparison against the sortable ISO ``decided_at``."""
        sql = "SELECT * FROM market_decisions"
        clauses: list[str] = []
        params: list = []
        if niche:
            clauses.append("niche=?")
            params.append(niche)
        if since_iso:
            clauses.append("decided_at >= ?")
            params.append(since_iso)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY decided_at DESC, decision_id DESC LIMIT ?"
        params.append(int(max(1, limit)))
        return [self._decision_row(r) for r in self._db.query(sql, tuple(params))]

    @staticmethod
    def _decision_row(r: sqlite3.Row) -> dict:
        d = dict(r)
        for raw, key in (("confidence_components_json", "confidence_components"),
                         ("evidence_used_json", "evidence_used"),
                         ("web_search_calls_json", "web_search_calls"),
                         ("data_wishlist_json", "data_wishlist"),
                         ("data_sources_consulted_json", "data_sources_consulted"),
                         ("key_points_json", "key_points"),
                         ("quant_flags_json", "quant_flags"),
                         ("market_state_at_decision_json", "market_state")):
            try:
                d[key] = json.loads(d.get(raw) or ("{}" if "components" in key
                                                   or "state" in key else "[]"))
            except (json.JSONDecodeError, ValueError):
                d[key] = {} if ("components" in key or "state" in key) else []
        if d.get("correct") is not None:
            d["correct"] = bool(d["correct"])
        return d
