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
from engine.prediction import Prediction
from venues.base import Fill, Order

_SCHEMA = """
CREATE TABLE IF NOT EXISTS predictions (
    prediction_id TEXT PRIMARY KEY,
    niche TEXT NOT NULL,
    market_id TEXT NOT NULL,
    venue TEXT NOT NULL,
    quant_prob REAL NOT NULL,
    final_prob REAL NOT NULL,
    confidence REAL,
    model_name TEXT,
    features_json TEXT,
    rationale TEXT,
    data_as_of REAL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_adjustments (
    prediction_id TEXT PRIMARY KEY REFERENCES predictions(prediction_id),
    requested_prob REAL,
    applied_prob REAL NOT NULL,
    vetoed INTEGER NOT NULL,
    clamped INTEGER NOT NULL,
    confidence REAL,
    rationale TEXT,
    data_requests INTEGER,
    model TEXT,
    error TEXT,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS bet_intents (
    intent_id TEXT PRIMARY KEY,
    prediction_id TEXT REFERENCES predictions(prediction_id),
    niche TEXT, market_id TEXT, venue TEXT,
    side TEXT, order_type TEXT, limit_price REAL,
    contracts INTEGER, stake_usd REAL,
    model_prob REAL, market_implied_prob REAL,
    expected_edge REAL, fee_per_contract REAL,
    guardian_approved INTEGER,
    guardian_reason TEXT,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY,
    intent_id TEXT,
    market_id TEXT, venue TEXT, side TEXT, order_type TEXT,
    quantity INTEGER, limit_price REAL, status TEXT,
    filled_quantity INTEGER,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS fills (
    fill_id TEXT PRIMARY KEY,
    order_id TEXT, market_id TEXT, venue TEXT, side TEXT,
    quantity INTEGER, price REAL, fee REAL, is_maker INTEGER,
    filled_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS outcomes (
    market_id TEXT PRIMARY KEY,
    venue TEXT,
    outcome_yes INTEGER NOT NULL,
    settled_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS guardian_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type TEXT NOT NULL,
    detail_json TEXT,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS source_health (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    healthy INTEGER NOT NULL,
    latency_ms REAL,
    detail TEXT,
    checked_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_predictions_market ON predictions(market_id);
CREATE INDEX IF NOT EXISTS idx_predictions_niche ON predictions(niche, created_at);
CREATE INDEX IF NOT EXISTS idx_fills_market ON fills(market_id);
CREATE INDEX IF NOT EXISTS idx_intents_market ON bet_intents(market_id);
"""


class Ledger:
    def __init__(self, path: str = "onus4_ledger.sqlite") -> None:
        self.path = path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA)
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
        self._execute(
            "INSERT OR REPLACE INTO predictions VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (p.prediction_id, p.niche, p.market_id, p.venue, p.quant_prob,
             p.final_prob, p.confidence, p.model_name,
             json.dumps(p.features, default=str), p.rationale,
             p.data_as_of, p.created_at),
        )
        adj = p.ai_adjustment
        if adj is not None:
            self._execute(
                "INSERT OR REPLACE INTO ai_adjustments VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (p.prediction_id, adj.requested_prob, adj.applied_prob,
                 int(adj.vetoed), int(adj.clamped), adj.confidence,
                 adj.rationale, adj.data_requests_made, adj.model, adj.error,
                 time.time()),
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
