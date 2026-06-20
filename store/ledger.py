"""SQLite ledger: every prediction, intent, order, fill, outcome, AI action,
and Guardian event. Append-only by convention — the ledger is the system's
memory and its honesty mechanism; nothing ever updates a prediction row.

sqlite3 + WAL is plenty for a single-process system and keeps the whole store
inspectable with one file and the sqlite3 CLI.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from typing import Any, Optional

from edge.edge_engine import BetIntent
from engine.confidence import effective_decision_confidence
from engine.prediction import Prediction
from store.migrations import LEDGER as LEDGER_MIGRATIONS
from venues.base import Fill, Order


class Ledger:
    def __init__(self, path: str = "onus4_ledger.sqlite") -> None:
        self.path = path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        # Versioned, idempotent migrations (see store/migrations.py): the ledger
        # upgrades its own schema on startup and is never deleted.
        LEDGER_MIGRATIONS.ensure_schema(self._conn)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def _execute(self, sql: str, params: tuple = ()) -> None:
        with self._lock:
            self._conn.execute(sql, params)
            self._conn.commit()

    def _query(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    # ------------------------------------------------------------- writes
    def record_prediction(self, p: Prediction) -> None:
        # Named columns (not positional VALUES) so Sprint 10's evidence columns —
        # confidence_components_json / decline_reason on predictions, and
        # evidence_used_json / data_wishlist_json / reasoning_human on
        # ai_adjustments — are written without breaking older rows.
        self._execute(
            "INSERT OR REPLACE INTO predictions "
            "(prediction_id, niche, market_id, venue, quant_prob, final_prob, "
            "confidence, model_name, features_json, rationale, data_as_of, "
            "created_at, confidence_components_json, decline_reason, "
            "data_sources_consulted_json) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (p.prediction_id, p.niche, p.market_id, p.venue, p.quant_prob,
             p.final_prob, p.confidence, p.model_name,
             json.dumps(p.features, default=str), p.rationale,
             p.data_as_of, p.created_at,
             json.dumps(p.confidence_components or {}, default=str),
             p.decline_reason or "",
             json.dumps(list(getattr(p, "data_sources_consulted", []) or []),
                        default=str)),
        )
        adj = p.ai_adjustment
        if adj is not None:
            self._execute(
                "INSERT OR REPLACE INTO ai_adjustments "
                "(prediction_id, requested_prob, applied_prob, vetoed, clamped, "
                "confidence, rationale, data_requests, model, error, created_at, "
                "evidence_used_json, data_wishlist_json, reasoning_human, "
                "summary, key_points_json, quant_flags_json) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (p.prediction_id, adj.requested_prob, adj.applied_prob,
                 int(adj.vetoed), int(adj.clamped), adj.confidence,
                 adj.rationale, adj.data_requests_made, adj.model, adj.error,
                 time.time(),
                 json.dumps(list(adj.evidence_used or []), default=str),
                 json.dumps(list(adj.data_wishlist or []), default=str),
                 adj.reasoning_human or "",
                 getattr(adj, "summary", "") or "",
                 json.dumps(list(getattr(adj, "key_points", []) or []),
                            default=str),
                 json.dumps(list(getattr(adj, "quant_flags", []) or []),
                            default=str)),
            )

    def record_intent(self, intent: BetIntent, guardian_approved: bool,
                      guardian_reason: str = "") -> None:
        self._execute(
            "INSERT OR REPLACE INTO bet_intents VALUES "
            "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (intent.intent_id, intent.prediction_id, intent.niche,
             intent.market_id, intent.venue, intent.side.value,
             intent.order_type.value, intent.limit_price, intent.contracts,
             intent.stake_usd, intent.model_prob, intent.market_implied_prob,
             intent.expected_edge, intent.fee_per_contract,
             int(guardian_approved), guardian_reason, intent.created_at),
        )

    def record_order(self, order: Order) -> None:
        self._execute(
            "INSERT OR REPLACE INTO orders VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (order.order_id, order.bet_intent_id, order.market_id, order.venue,
             order.side.value, order.order_type.value, order.quantity,
             order.limit_price, order.status.value, order.filled_quantity,
             order.created_at),
        )

    def record_fill(self, fill: Fill) -> None:
        self._execute(
            "INSERT OR REPLACE INTO fills VALUES (?,?,?,?,?,?,?,?,?,?)",
            (fill.fill_id, fill.order_id, fill.market_id, fill.venue,
             fill.side.value, fill.quantity, fill.price, fill.fee,
             int(fill.is_maker), fill.filled_at),
        )

    def record_outcome(self, market_id: str, venue: str, outcome_yes: bool,
                       settled_at: float | None = None) -> None:
        self._execute(
            "INSERT OR REPLACE INTO outcomes VALUES (?,?,?,?)",
            (market_id, venue, int(outcome_yes), settled_at or time.time()),
        )

    def record_guardian_event(self, event_type: str, detail: dict) -> None:
        self._execute(
            "INSERT INTO guardian_events (event_type, detail_json, created_at) "
            "VALUES (?,?,?)",
            (event_type, json.dumps(detail, default=str), time.time()),
        )

    def record_source_health(self, health) -> None:
        self._execute(
            "INSERT INTO source_health (source, healthy, latency_ms, detail, checked_at) "
            "VALUES (?,?,?,?,?)",
            (health.name, int(health.healthy), health.latency_ms,
             health.detail, health.checked_at),
        )

    # ------------------------------------------------------------- maintenance
    def purge_niche(self, niche: str) -> dict:
        """Hard-delete every ledger row belonging to ``niche`` — predictions and
        their AI adjustments, bet intents, the orders/fills under them, and the
        settled outcomes for the niche's markets. Returns ``{table: rows}``.

        The ledger is append-only by convention; this is the deliberate, operator
        -only exception used by a full niche wipe ('start completely fresh'). It
        runs as ONE atomic transaction so a niche is never left half-purged.
        Raises ValueError on an empty niche so a typo can never wipe nothing."""
        if not niche:
            raise ValueError("niche is required")
        # (label, sql) in dependency-safe order: children before parents, and the
        # outcomes/ai_adjustments subqueries resolve before predictions go.
        steps = (
            ("ai_adjustments",
             "DELETE FROM ai_adjustments WHERE prediction_id IN "
             "(SELECT prediction_id FROM predictions WHERE niche = ?)"),
            ("fills",
             "DELETE FROM fills WHERE order_id IN (SELECT order_id FROM orders "
             "WHERE intent_id IN (SELECT intent_id FROM bet_intents "
             "WHERE niche = ?))"),
            ("orders",
             "DELETE FROM orders WHERE intent_id IN "
             "(SELECT intent_id FROM bet_intents WHERE niche = ?)"),
            ("bet_intents", "DELETE FROM bet_intents WHERE niche = ?"),
            ("outcomes",
             "DELETE FROM outcomes WHERE market_id IN "
             "(SELECT market_id FROM predictions WHERE niche = ?)"),
            ("predictions", "DELETE FROM predictions WHERE niche = ?"),
        )
        deleted: dict[str, int] = {}
        with self._lock:
            try:
                for label, sql in steps:
                    cur = self._conn.execute(sql, (niche,))
                    deleted[label] = max(0, cur.rowcount or 0)
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return deleted

    # ------------------------------------------------------------- reads
    def settled_predictions(self, niche: str | None = None,
                            since: float = 0.0) -> list[dict]:
        """Predictions joined to settled outcomes — calibration's raw input.
        Includes the quant prob, final prob, and AI columns so the AI's
        contribution is separable."""
        sql = (
            "SELECT p.*, o.outcome_yes, a.requested_prob AS ai_requested_prob, "
            "a.applied_prob AS ai_applied_prob, a.vetoed AS ai_vetoed "
            "FROM predictions p "
            "JOIN outcomes o ON o.market_id = p.market_id AND o.venue = p.venue "
            "LEFT JOIN ai_adjustments a ON a.prediction_id = p.prediction_id "
            "WHERE p.created_at >= ?"
        )
        params: list[Any] = [since]
        if niche:
            sql += " AND p.niche = ?"
            params.append(niche)
        return [dict(r) for r in self._query(sql, tuple(params))]

    def recent_predictions_with_ai(self, niche: str | None = None,
                                   since: float = 0.0,
                                   limit: int = 500) -> list[dict]:
        """Recent predictions joined to their AI adjustment + any settled
        outcome — the audit sampler's reasoning feed. Newest first. Carries the
        quant/final probs, both confidences, the AI rationale text (for
        diagnostic-keyword detection), and whether it was vetoed/clamped."""
        sql = (
            "SELECT p.prediction_id, p.niche, p.market_id, p.model_name, "
            "p.quant_prob, p.final_prob, p.confidence, p.rationale, "
            "p.features_json, p.created_at, "
            "a.requested_prob AS ai_requested_prob, "
            "a.applied_prob AS ai_applied_prob, "
            "a.confidence AS ai_confidence, a.rationale AS ai_rationale, "
            "a.vetoed AS ai_vetoed, a.clamped AS ai_clamped, "
            "a.data_requests AS ai_data_requests, a.error AS ai_error, "
            "o.outcome_yes "
            "FROM predictions p "
            "LEFT JOIN ai_adjustments a ON a.prediction_id = p.prediction_id "
            "LEFT JOIN outcomes o ON o.market_id = p.market_id "
            "WHERE p.created_at >= ?"
        )
        params: list[Any] = [since]
        if niche:
            sql += " AND p.niche = ?"
            params.append(niche)
        sql += " ORDER BY p.created_at DESC LIMIT ?"
        params.append(int(max(1, limit)))
        out = []
        for r in self._query(sql, tuple(params)):
            d = dict(r)
            if d.get("outcome_yes") is not None:
                d["outcome_yes"] = bool(d["outcome_yes"])
            out.append(d)
        return out

    def realized_pnl(self, since: float = 0.0,
                     niche: str | None = None,
                     market_id: str | None = None) -> float:
        """P&L of settled fills since a timestamp (USD). A YES fill at price
        c pays (1−c) per contract on YES settlement, −c otherwise; mirrored
        for NO. Fees subtracted."""
        sql = (
            "SELECT f.side, f.quantity, f.price, f.fee, o2.outcome_yes "
            "FROM fills f "
            "JOIN outcomes o2 ON o2.market_id = f.market_id "
            "WHERE f.filled_at >= ?"
        )
        params: list[Any] = [since]
        if niche:
            sql += (" AND f.order_id IN (SELECT order_id FROM orders WHERE "
                    "intent_id IN (SELECT intent_id FROM bet_intents WHERE niche = ?))")
            params.append(niche)
        if market_id:
            sql += " AND f.market_id = ?"
            params.append(market_id)
        pnl = 0.0
        for r in self._query(sql, tuple(params)):
            yes_cost = r["price"]
            if r["side"] == "yes":
                payoff = (1.0 - yes_cost) if r["outcome_yes"] else -yes_cost
            else:
                no_cost = 1.0 - yes_cost
                payoff = (1.0 - no_cost) if not r["outcome_yes"] else -no_cost
            pnl += payoff * r["quantity"] - r["fee"]
        return round(pnl, 2)

    def open_exposure(self, market_id: str | None = None,
                      niche: str | None = None) -> float:
        """Dollars at risk on fills in markets without a settled outcome."""
        sql = (
            "SELECT f.side, f.quantity, f.price, b.niche FROM fills f "
            "LEFT JOIN orders o ON o.order_id = f.order_id "
            "LEFT JOIN bet_intents b ON b.intent_id = o.intent_id "
            "WHERE f.market_id NOT IN (SELECT market_id FROM outcomes)"
        )
        params: list[Any] = []
        if market_id:
            sql += " AND f.market_id = ?"
            params.append(market_id)
        if niche:
            sql += " AND b.niche = ?"
            params.append(niche)
        exposure = 0.0
        for r in self._query(sql, tuple(params)):
            cost = r["price"] if r["side"] == "yes" else 1.0 - r["price"]
            exposure += cost * r["quantity"]
        return round(exposure, 2)

    def latest_prediction(self, market_id: str) -> Optional[dict]:
        """Most recent prediction recorded for a market (settlement embeds
        need the niche and the probability we went in with)."""
        rows = self._query(
            "SELECT * FROM predictions WHERE market_id = ? "
            "ORDER BY created_at DESC LIMIT 1", (market_id,))
        return dict(rows[0]) if rows else None

    def audit_row_for_market(self, market_id: str) -> Optional[dict]:
        """The newest prediction for ``market_id`` joined to its AI adjustment,
        shaped exactly like ``recent_predictions_with_ai`` rows. Lets the audit
        sampler enrich a candidate it only knows by market_id (e.g. a startup
        decision committed outside the rolling lookback window) with the real
        quant/final probs, confidences, AI rationale, and features — so those
        rows are auditable instead of surfacing with subject='' and
        market_type='unknown'. None when the market has no prediction."""
        rows = self._query(
            "SELECT p.prediction_id, p.niche, p.market_id, p.model_name, "
            "p.quant_prob, p.final_prob, p.confidence, p.rationale, "
            "p.features_json, p.created_at, "
            "a.applied_prob AS ai_applied_prob, "
            "a.confidence AS ai_confidence, a.rationale AS ai_rationale, "
            "a.vetoed AS ai_vetoed "
            "FROM predictions p "
            "LEFT JOIN ai_adjustments a ON a.prediction_id = p.prediction_id "
            "WHERE p.market_id = ? ORDER BY p.created_at DESC LIMIT 1",
            (market_id,))
        return dict(rows[0]) if rows else None

    def decision_view(self, market_id: str) -> Optional[dict]:
        """The latest prediction for a market, normalized into the view the
        DecisionMaker consumes (Sprint 10 §A). Joins the AI adjustment so the
        snapshot carries the bot's reasoning, cited evidence, and data wishlist.
        Returns None when the market has no prediction yet."""
        rows = self._query(
            "SELECT p.niche, p.market_id, p.quant_prob, p.final_prob, "
            "p.confidence, p.model_name, p.rationale, p.confidence_components_json, "
            "p.decline_reason, p.data_sources_consulted_json, "
            "a.applied_prob AS ai_applied_prob, "
            "a.confidence AS ai_confidence, a.rationale AS ai_rationale, "
            "a.reasoning_human, a.evidence_used_json, a.data_wishlist_json, "
            "a.summary AS ai_summary, a.key_points_json, a.quant_flags_json, "
            "a.error AS ai_error "
            "FROM predictions p LEFT JOIN ai_adjustments a "
            "ON a.prediction_id = p.prediction_id "
            "WHERE p.market_id = ? ORDER BY p.created_at DESC LIMIT 1",
            (market_id,))
        if not rows:
            return None
        r = dict(rows[0])

        def _loads(raw, default):
            try:
                return json.loads(raw) if raw else default
            except (json.JSONDecodeError, ValueError):
                return default

        reasoning = (r.get("reasoning_human") or r.get("ai_rationale")
                     or r.get("rationale") or "")
        # The decision should act on the most defensible confidence available:
        # the quant's objective number, raised toward the AI researcher's own
        # confidence when the AI actually ran and the quant is still unproven
        # (see engine.confidence.effective_decision_confidence). The raw quant
        # breakdown is preserved untouched in confidence_components.
        components = _loads(r.get("confidence_components_json"), {})
        confidence = effective_decision_confidence(
            r.get("confidence") or 0.0, r.get("ai_confidence"),
            components.get("sample_size_factor"))
        return {
            "market_id": r.get("market_id"),
            "niche": r.get("niche"),
            "probability": r.get("final_prob"),
            "confidence": confidence,
            "confidence_components": components,
            "quant_prob": r.get("quant_prob"),
            "quant_model": r.get("model_name"),
            "ai_adjusted_prob": r.get("ai_applied_prob"),
            "ai_confidence": r.get("ai_confidence"),
            "ai_reasoning": reasoning,
            "summary": r.get("ai_summary") or "",
            "key_points": _loads(r.get("key_points_json"), []),
            "quant_flags": _loads(r.get("quant_flags_json"), []),
            "evidence_used": _loads(r.get("evidence_used_json"), []),
            "data_wishlist": _loads(r.get("data_wishlist_json"), []),
            "data_sources_consulted": _loads(
                r.get("data_sources_consulted_json"), []),
            "decline_reason": r.get("decline_reason") or "",
        }

    def niche_performance(self, niche: str, since: float = 0.0) -> dict:
        """Bet-level performance for the calibration report: total bets,
        win rate over settled markets, ROI on settled stake."""
        bets = self._query(
            "SELECT COUNT(*) AS n FROM bet_intents "
            "WHERE guardian_approved = 1 AND niche = ? AND created_at >= ?",
            (niche, since))[0]["n"]
        rows = self._query(
            "SELECT f.market_id, f.side, f.quantity, f.price, f.fee, "
            "o2.outcome_yes FROM fills f "
            "JOIN outcomes o2 ON o2.market_id = f.market_id "
            "JOIN orders o ON o.order_id = f.order_id "
            "JOIN bet_intents b ON b.intent_id = o.intent_id "
            "WHERE b.niche = ? AND f.filled_at >= ?", (niche, since))
        by_market: dict[str, float] = {}
        staked = 0.0
        for r in rows:
            cost = r["price"] if r["side"] == "yes" else 1.0 - r["price"]
            if r["side"] == "yes":
                payoff = (1.0 - cost) if r["outcome_yes"] else -cost
            else:
                payoff = (1.0 - cost) if not r["outcome_yes"] else -cost
            pnl = payoff * r["quantity"] - r["fee"]
            by_market[r["market_id"]] = by_market.get(r["market_id"], 0.0) + pnl
            staked += cost * r["quantity"] + r["fee"]
        wins = sum(1 for v in by_market.values() if v > 0)
        settled = len(by_market)
        pnl_total = sum(by_market.values())
        return {
            "total_bets": bets,
            "settled_markets": settled,
            "wins": wins,
            "win_rate": (wins / settled) if settled else None,
            "staked": round(staked, 2),
            "roi": (pnl_total / staked) if staked > 0 else None,
        }

    def unsettled_markets(self) -> list[str]:
        rows = self._query(
            "SELECT DISTINCT market_id FROM fills "
            "WHERE market_id NOT IN (SELECT market_id FROM outcomes)"
        )
        return [r["market_id"] for r in rows]

    def latest_source_health(self) -> list[dict]:
        rows = self._query(
            "SELECT s.* FROM source_health s "
            "JOIN (SELECT source, MAX(checked_at) m FROM source_health GROUP BY source) x "
            "ON x.source = s.source AND x.m = s.checked_at"
        )
        return [dict(r) for r in rows]
