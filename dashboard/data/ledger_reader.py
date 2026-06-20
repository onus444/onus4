"""Read-only views over the append-only ledger.

P&L math mirrors ``store.ledger.Ledger.realized_pnl`` (YES fill at price c pays
(1−c) on YES settlement, −c otherwise; mirrored for NO; fees subtracted) so the
dashboard's numbers agree with the bot's to the cent. No writes ever happen
here.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from typing import Optional

from dashboard.data._conn import ro_connect

log = logging.getLogger(__name__)


def _loads(raw, default):
    """Parse a JSON column into a Python value, tolerating NULL/garbage."""
    try:
        return json.loads(raw) if raw else default
    except (json.JSONDecodeError, ValueError, TypeError):
        return default


def _q(path: str, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    try:
        with ro_connect(path) as conn:
            return conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        log.warning("ledger_reader query failed: %s", exc)
        return []


def _day_start() -> float:
    """Local midnight, matching Guardian's ``_day_start`` so 'today' agrees."""
    now = time.localtime()
    return time.mktime((now.tm_year, now.tm_mon, now.tm_mday,
                        0, 0, 0, 0, 0, -1))


def _fill_pnl(side: str, price: float, quantity: int, fee: float,
              outcome_yes: int) -> float:
    if side == "yes":
        payoff = (1.0 - price) if outcome_yes else -price
    else:
        no_cost = 1.0 - price
        payoff = (1.0 - no_cost) if not outcome_yes else -no_cost
    return payoff * quantity - fee


def realized_pnl(path: str, since: float = 0.0,
                 niche: Optional[str] = None,
                 market_id: Optional[str] = None) -> float:
    sql = ("SELECT f.side, f.quantity, f.price, f.fee, o2.outcome_yes "
           "FROM fills f JOIN outcomes o2 ON o2.market_id = f.market_id "
           "WHERE f.filled_at >= ?")
    params: list = [since]
    if niche:
        sql += (" AND f.order_id IN (SELECT order_id FROM orders WHERE "
                "intent_id IN (SELECT intent_id FROM bet_intents WHERE niche=?))")
        params.append(niche)
    if market_id:
        sql += " AND f.market_id = ?"
        params.append(market_id)
    pnl = sum(_fill_pnl(r["side"], r["price"], r["quantity"], r["fee"],
                        r["outcome_yes"]) for r in _q(path, sql, tuple(params)))
    return round(pnl, 2)


def get_pnl_today(path: str) -> float:
    return realized_pnl(path, since=_day_start())


def get_pnl_week(path: str) -> float:
    return realized_pnl(path, since=time.time() - 7 * 86400)


def open_exposure(path: str, niche: Optional[str] = None) -> float:
    sql = ("SELECT f.side, f.quantity, f.price, b.niche FROM fills f "
           "LEFT JOIN orders o ON o.order_id = f.order_id "
           "LEFT JOIN bet_intents b ON b.intent_id = o.intent_id "
           "WHERE f.market_id NOT IN (SELECT market_id FROM outcomes)")
    params: tuple = ()
    if niche:
        sql += " AND b.niche = ?"
        params = (niche,)
    exposure = 0.0
    for r in _q(path, sql, params):
        cost = r["price"] if r["side"] == "yes" else 1.0 - r["price"]
        exposure += cost * r["quantity"]
    return round(exposure, 2)


def get_recent_bets(path: str, limit: int = 50) -> list[dict]:
    """Approved bet intents, newest first."""
    rows = _q(path,
              "SELECT intent_id, niche, market_id, side, order_type, "
              "limit_price, contracts, stake_usd, expected_edge, "
              "guardian_approved, created_at FROM bet_intents "
              "WHERE guardian_approved = 1 ORDER BY created_at DESC LIMIT ?",
              (int(max(1, limit)),))
    return [dict(r) for r in rows]


def get_recent_fills(path: str, limit: int = 50) -> list[dict]:
    rows = _q(path,
              "SELECT fill_id, order_id, market_id, side, quantity, price, fee, "
              "is_maker, filled_at FROM fills ORDER BY filled_at DESC LIMIT ?",
              (int(max(1, limit)),))
    out = []
    for r in rows:
        d = dict(r)
        d["is_maker"] = bool(d.get("is_maker"))
        out.append(d)
    return out


def get_guardian_events(path: str, limit: int = 50) -> list[dict]:
    rows = _q(path, "SELECT event_type, detail_json, created_at FROM "
              "guardian_events ORDER BY created_at DESC LIMIT ?",
              (int(max(1, limit)),))
    return [dict(r) for r in rows]


def get_recent_settlements(path: str, niche: Optional[str] = None,
                           limit: int = 30) -> list[dict]:
    """Settled markets with realized P&L and the probability we went in with.
    One row per settled market (P&L summed across its fills)."""
    sql = ("SELECT o.market_id, o.outcome_yes, o.settled_at, "
           "p.niche, p.final_prob, p.quant_prob "
           "FROM outcomes o LEFT JOIN predictions p ON p.market_id = o.market_id "
           "AND p.created_at = (SELECT MAX(created_at) FROM predictions p2 "
           "WHERE p2.market_id = o.market_id)")
    params: list = []
    if niche:
        sql += " WHERE p.niche = ?"
        params.append(niche)
    sql += " ORDER BY o.settled_at DESC LIMIT ?"
    params.append(int(max(1, limit)))
    out = []
    for r in _q(path, sql, tuple(params)):
        outcome_yes = bool(r["outcome_yes"])
        final = r["final_prob"]
        out.append({
            "market_id": r["market_id"],
            "niche": r["niche"],
            "outcome_yes": outcome_yes,
            "settled_at": r["settled_at"],
            "final_prob": final,
            "quant_prob": r["quant_prob"],
            "correct": (final is not None and (final >= 0.5) == outcome_yes),
            "pnl": realized_pnl(path, market_id=r["market_id"]),
        })
    return out


def get_latest_prediction(path: str, market_id: str) -> Optional[dict]:
    """Most recent ledger prediction for a market joined to its AI adjustment —
    the source for the prediction-detail confidence + AI-reasoning panels."""
    rows = _q(path,
              "SELECT p.*, a.requested_prob AS ai_requested_prob, "
              "a.applied_prob AS ai_applied_prob, a.vetoed AS ai_vetoed, "
              "a.clamped AS ai_clamped, a.confidence AS ai_confidence, "
              "a.rationale AS ai_rationale, a.model AS ai_model, "
              "a.summary AS ai_summary, a.key_points_json, a.quant_flags_json, "
              "a.error AS ai_error, a.data_requests AS ai_data_requests "
              "FROM predictions p LEFT JOIN ai_adjustments a "
              "ON a.prediction_id = p.prediction_id "
              "WHERE p.market_id = ? ORDER BY p.created_at DESC LIMIT 1",
              (market_id,))
    if not rows:
        return None
    row = dict(rows[0])
    row["key_points"] = _loads(row.get("key_points_json"), [])
    row["quant_flags"] = _loads(row.get("quant_flags_json"), [])
    return row


def get_ai_call_history(path: str, filters: Optional[dict] = None,
                        limit: int = 200) -> list[dict]:
    """Every AI orchestrator call (a ledger prediction with an ai_adjustments
    row), newest first, joined to the settled outcome so 'was it right' and
    'helped/hurt' are answerable. ``filters``: niche, human_only (unused yet),
    helped ('helped'|'hurt'|'none'), conf_min, conf_max."""
    filters = filters or {}
    sql = ("SELECT p.prediction_id, p.niche, p.market_id, p.model_name, "
           "p.quant_prob, p.final_prob, p.confidence, p.created_at, "
           "a.requested_prob, a.applied_prob, a.confidence AS ai_confidence, "
           "a.rationale, a.model AS ai_model, a.vetoed, a.clamped, a.error, "
           "o.outcome_yes "
           "FROM predictions p JOIN ai_adjustments a "
           "ON a.prediction_id = p.prediction_id "
           "LEFT JOIN outcomes o ON o.market_id = p.market_id "
           "WHERE 1 = 1")
    params: list = []
    if filters.get("niche"):
        sql += " AND p.niche = ?"
        params.append(filters["niche"])
    if filters.get("conf_min") is not None:
        sql += " AND a.confidence >= ?"
        params.append(float(filters["conf_min"]))
    if filters.get("conf_max") is not None:
        sql += " AND a.confidence <= ?"
        params.append(float(filters["conf_max"]))
    sql += " ORDER BY p.created_at DESC LIMIT ?"
    params.append(int(max(1, limit)))

    out = []
    for r in _q(path, sql, tuple(params)):
        d = dict(r)
        quant, final = d.get("quant_prob"), d.get("final_prob")
        d["delta"] = (final - quant) if (final is not None
                                         and quant is not None) else None
        outcome = d.get("outcome_yes")
        d["settled"] = outcome is not None
        d["was_right"] = (final is not None and outcome is not None
                          and (final >= 0.5) == bool(outcome))
        # Did the AI move the final prob closer to the realized outcome?
        helped = "n/a"
        if (outcome is not None and quant is not None and final is not None
                and abs(final - quant) > 1e-9):
            o = 1.0 if outcome else 0.0
            helped = "helped" if abs(final - o) < abs(quant - o) else "hurt"
        elif outcome is not None:
            helped = "none"
        d["helped"] = helped
        out.append(d)

    want = filters.get("helped")
    if want in ("helped", "hurt", "none"):
        out = [r for r in out if r["helped"] == want]
    return out


def get_market_ai_history(path: str, market_id: str) -> list[dict]:
    """Every AI orchestrator call on a market in chronological order — the
    'watch the AI's thinking evolve' panel. Each entry carries the quant prob it
    started from, what it applied, its confidence, model, and rationale."""
    rows = _q(path,
              "SELECT p.created_at, p.quant_prob, p.final_prob, "
              "a.requested_prob, a.applied_prob, a.confidence, a.rationale, "
              "a.model, a.vetoed, a.clamped, a.error "
              "FROM predictions p JOIN ai_adjustments a "
              "ON a.prediction_id = p.prediction_id "
              "WHERE p.market_id = ? ORDER BY p.created_at ASC", (market_id,))
    return [dict(r) for r in rows]


def get_bet_intent(path: str, market_id: str) -> Optional[dict]:
    """The most recent bet intent recorded for a market (for the fee/edge
    panel on the prediction-detail page). None if we never sized a bet."""
    rows = _q(path, "SELECT * FROM bet_intents WHERE market_id = ? "
              "ORDER BY created_at DESC LIMIT 1", (market_id,))
    return dict(rows[0]) if rows else None


def latest_prediction_features(path: str, market_id: str) -> dict:
    """Parse ``features_json`` from the latest ledger prediction for a market."""
    rows = _q(path,
              "SELECT features_json FROM predictions WHERE market_id = ? "
              "ORDER BY created_at DESC LIMIT 1", (market_id,))
    if not rows:
        return {}
    return _loads(rows[0]["features_json"], {})


def get_niche_models(path: str, niche: str) -> list[str]:
    """Distinct model names the bot has actually run for this niche (so the
    dashboard can list 'active models' without importing the niche)."""
    rows = _q(path, "SELECT DISTINCT model_name FROM predictions WHERE "
              "niche = ? AND model_name IS NOT NULL ORDER BY model_name",
              (niche,))
    return [r["model_name"] for r in rows if r["model_name"]]


def get_ai_weekly_cost(path: str, est_cost_per_call: float = 0.01) -> dict:
    """Approximate AI spend over the last 7 days from the ledger: successful
    AI calls × an estimated per-call cost (exact spend is reconciled by the
    provider; the live daily figure comes from the orchestrator snapshot)."""
    rows = _q(path,
              "SELECT COUNT(*) AS calls, SUM(CASE WHEN error IS NULL OR "
              "error = '' THEN 0 ELSE 1 END) AS errors FROM ai_adjustments "
              "WHERE created_at >= ?", (time.time() - 7 * 86400,))
    calls = int(rows[0]["calls"]) if rows else 0
    return {"calls": calls, "est_cost_usd": round(calls * est_cost_per_call, 2)}
