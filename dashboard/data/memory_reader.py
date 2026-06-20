"""Read-only views over the market-memory database.

Surgical queries returning plain dicts — no MarketMemory instance, no ORM. Each
call opens its own read-only connection (cheap; SQLite connection setup is
microseconds) and is defensive against a not-yet-migrated database (returns an
empty result rather than raising). The dashboard renders these; it never writes
here.
"""

from __future__ import annotations

import calendar
import json
import logging
import sqlite3
import time
from typing import Optional

from dashboard.data._conn import ro_connect
from engine.niche_labels import outcome_labels_for_niche

log = logging.getLogger(__name__)


def _q(path: str, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    """Run a read-only query; an absent table (older DB) yields []."""
    try:
        with ro_connect(path) as conn:
            return conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        log.warning("memory_reader query failed: %s", exc)
        return []


def _parse_meta(raw: Optional[str]) -> dict:
    try:
        return json.loads(raw or "{}")
    except (json.JSONDecodeError, ValueError):
        return {}


def _market_dict(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["metadata"] = _parse_meta(d.get("metadata_json"))
    d["volume"] = d.get("volume_at_close") or d.get("volume_at_discovery") or 0
    d["following"] = bool(d.get("following"))
    d["settled"] = bool(d.get("settled"))
    if d.get("outcome_yes") is not None:
        d["outcome_yes"] = bool(d["outcome_yes"])
    # Convenience: the two subjects (players/teams) the market is about.
    meta = d["metadata"]
    d["subject_a"] = (meta.get("player_a") or meta.get("team_a")
                      or meta.get("subject_a"))
    d["subject_b"] = (meta.get("player_b") or meta.get("team_b")
                      or meta.get("subject_b"))
    # The TYPE of bet, for the dashboard's sortable/filterable "Bet Type" badge.
    # Discovery stamps a human ``bet_type`` label into metadata; fall back to a
    # title-cased market_type for any older row that predates the stamp.
    d["market_type"] = meta.get("market_type")
    d["bet_type"] = meta.get("bet_type") or (
        str(meta.get("market_type")).replace("_", " ").title()
        if meta.get("market_type") else "")
    # Plain-language meaning of the YES/NO sides so a bare direction badge is
    # legible (YES = "Colorado Rockies wins", not bare "YES"). Routed through
    # the niche's label module when one exists (MLB uses canonical team names).
    niche = d.get("niche") or ""
    labels = outcome_labels_for_niche(niche, meta)
    d["yes_label"] = labels.yes
    d["no_label"] = labels.no
    d["subject_handle"] = labels.subject
    return d


# The latest prediction per market, joined onto a market row. One correlated
# subquery keeps it to a single round-trip and uses idx_mp_market.
_LATEST_PRED = (
    "LEFT JOIN market_predictions mp ON mp.id = "
    "(SELECT id FROM market_predictions p WHERE p.market_id = d.market_id "
    " ORDER BY p.id DESC LIMIT 1)")
_PRED_COLS = (
    "mp.model_prob, mp.ai_adjusted_prob, mp.implied_prob, mp.net_edge, "
    "mp.decision, mp.pass_reason, mp.predicted_at, mp.outcome_correct")


def get_active_predictions(path: str, niche: str, status: str = "all",
                           limit: int = 200) -> list[dict]:
    """Open markets in a niche with their latest prediction. ``status`` is
    'all' | 'followed' | 'unfollowed'. Ordered by priority then volume — the
    front-end re-sorts client-side."""
    where = "WHERE d.niche = ? AND d.settled = 0"
    params: list = [niche]
    if status == "followed":
        where += " AND COALESCE(d.following, 0) = 1"
    elif status == "unfollowed":
        where += " AND COALESCE(d.following, 0) = 0"
    rows = _q(path,
              f"SELECT d.*, {_PRED_COLS} FROM discovered_markets d "
              f"{_LATEST_PRED} {where} "
              "ORDER BY COALESCE(d.priority_score, 0) DESC, "
              "COALESCE(d.volume_at_close, 0) DESC LIMIT ?",
              (*params, int(max(1, limit))))
    return [_market_dict(r) for r in rows]


def get_settled_markets(path: str, niche: str, limit: int = 30) -> list[dict]:
    """Recently settled markets for the niche (the audit/track-record tab)."""
    rows = _q(path,
              f"SELECT d.*, {_PRED_COLS} FROM discovered_markets d "
              f"{_LATEST_PRED} WHERE d.niche = ? AND d.settled = 1 "
              "ORDER BY d.last_seen_at DESC LIMIT ?",
              (niche, int(max(1, limit))))
    return [_market_dict(r) for r in rows]


def get_niche_memory_summary(path: str, niche: str) -> dict:
    """Read-only per-table row counts of what memory holds for ``niche`` — the
    same inventory the maintenance repo's reset acts on, so the control page can
    show the operator exactly what a wipe would clear. Defensive: a missing table
    counts as 0."""
    from store.repos.maintenance import NICHE_MEMORY_TABLES
    counts: dict[str, int] = {}
    for table in NICHE_MEMORY_TABLES:
        rows = _q(path, f"SELECT COUNT(*) AS c FROM {table} WHERE niche = ?",
                  (niche,))
        counts[table] = int(rows[0]["c"]) if rows else 0
    return {"niche": niche, "counts": counts,
            "labels": dict(NICHE_MEMORY_TABLES)}


def get_prediction_detail(path: str, market_id: str) -> dict:
    """Everything memory holds about one market: the row, the full prediction
    history (for the probability-over-time chart), and any data-wishlist items
    raised against it. Ledger-side AI reasoning is merged by the route."""
    rows = _q(path, "SELECT * FROM discovered_markets WHERE market_id = ? "
              "LIMIT 1", (market_id,))
    if not rows:
        return {}
    market = _market_dict(rows[0])
    history = _q(path,
                 "SELECT predicted_at, model_prob, ai_adjusted_prob, "
                 "implied_prob, net_edge, decision, pass_reason, "
                 "outcome_correct FROM market_predictions WHERE market_id = ? "
                 "ORDER BY id ASC", (market_id,))
    wishlist = _q(path, "SELECT * FROM pending_data_requests WHERE "
                  "market_id = ? ORDER BY created_at", (market_id,))
    preds = [dict(r) for r in history]
    return {
        "market": market,
        "prediction_history": preds,
        "latest": preds[-1] if preds else None,
        "data_wishlist": [dict(r) for r in wishlist],
    }


def get_subject_history(path: str, niche: str, subject: str,
                        limit: int = 50) -> list[dict]:
    """Past settled markets featuring this subject (player/team), newest
    first — the cross-market track record on a name."""
    if not subject:
        return []
    rows = _q(path,
              "SELECT market_id, predicted_prob, ai_adjusted_prob, outcome_yes, "
              "market_type, settled_at FROM model_predictions_settled "
              "WHERE niche = ? AND LOWER(subjects_json) LIKE ? "
              "ORDER BY settled_at DESC LIMIT ?",
              (niche, f"%{subject.lower()}%", int(max(1, limit))))
    out = []
    for r in rows:
        d = dict(r)
        if d.get("outcome_yes") is not None:
            d["outcome_yes"] = bool(d["outcome_yes"])
        out.append(d)
    return out


def get_followed_markets(path: str, niche: Optional[str] = None) -> list[dict]:
    sql = ("SELECT * FROM discovered_markets WHERE COALESCE(following, 0) = 1 "
           "AND settled = 0")
    params: tuple = ()
    if niche:
        sql += " AND niche = ?"
        params = (niche,)
    sql += " ORDER BY COALESCE(priority_score, 0) DESC"
    return [_market_dict(r) for r in _q(path, sql, params)]


def get_data_wishlist_log(path: str, limit: int = 100) -> list[dict]:
    """The AI's standing data wishlist: each pending/fulfilled request with how
    many markets have asked for the same source."""
    rows = _q(path,
              "SELECT p.*, (SELECT COUNT(*) FROM pending_data_requests q "
              " WHERE q.data_source = p.data_source) AS times_requested "
              "FROM pending_data_requests p "
              "ORDER BY (p.status = 'pending') DESC, p.created_at DESC LIMIT ?",
              (int(max(1, limit)),))
    return [dict(r) for r in rows]


def get_ai_data_requests(path: str, niche: Optional[str] = None,
                         limit: int = 200) -> list[dict]:
    """Historical AI data-source requests with whether they moved the number —
    the 'what did the AI ask for, did it help' record."""
    sql = ("SELECT niche, market_id, source_name, request_type, "
           "request_params_json, was_useful, delta_prob, created_at "
           "FROM ai_data_requests")
    params: tuple = ()
    if niche:
        sql += " WHERE niche = ?"
        params = (niche,)
    sql += " ORDER BY created_at DESC LIMIT ?"
    rows = _q(path, sql, (*params, int(max(1, limit))))
    out = []
    for r in rows:
        d = dict(r)
        d["was_useful"] = bool(d.get("was_useful"))
        out.append(d)
    return out


def get_capability_status(path: str) -> list[dict]:
    """Online capabilities + any still-pending capability requests (markets
    waiting on a build that hasn't completed)."""
    online = _q(path, "SELECT name, niche, added_at FROM capabilities "
                "ORDER BY added_at DESC")
    pending = _q(path,
                 "SELECT name, niche, COUNT(*) AS pending_markets "
                 "FROM capability_pending WHERE COALESCE(resolved, 0) = 0 "
                 "GROUP BY name, niche")
    out = [{"name": r["name"], "niche": r["niche"], "added_at": r["added_at"],
            "status": "online"} for r in online]
    for r in pending:
        out.append({"name": r["name"], "niche": r["niche"],
                    "added_at": None, "status": "pending",
                    "pending_markets": r["pending_markets"]})
    return out


def get_niche_overview(path: str, niche: str) -> dict:
    """Memory-side counts for a niche's home card / header: watching / followed
    / settled-today, and prediction volume over the last cycle & 24h."""
    def scalar(sql: str, params: tuple = ()) -> int:
        rows = _q(path, sql, params)
        return int(rows[0][0]) if rows else 0

    watching = scalar("SELECT COUNT(*) FROM discovered_markets WHERE niche = ? "
                      "AND settled = 0", (niche,))
    followed = scalar("SELECT COUNT(*) FROM discovered_markets WHERE niche = ? "
                      "AND settled = 0 AND COALESCE(following, 0) = 1", (niche,))
    settled_today = scalar(
        "SELECT COUNT(*) FROM model_predictions_settled WHERE niche = ? "
        "AND substr(settled_at, 1, 10) = strftime('%Y-%m-%d', 'now')",
        (niche,))
    preds_24h = scalar(
        "SELECT COUNT(*) FROM market_predictions WHERE niche = ? "
        "AND predicted_at >= datetime('now', '-1 day')", (niche,))
    return {
        "niche": niche,
        "watching": watching,
        "followed": followed,
        "settled_today": settled_today,
        "predictions_24h": preds_24h,
    }


def get_known_niches(path: str) -> list[str]:
    """Distinct niches that appear in memory (so the dashboard can enumerate
    them without importing the niche registry)."""
    rows = _q(path, "SELECT DISTINCT niche FROM discovered_markets "
              "ORDER BY niche")
    return [r["niche"] for r in rows]


def list_niche_statuses(path: str) -> dict:
    """The niche on/off toggle rows keyed by niche name (Sprint 13) — the Control
    panel's Niches section reads this to render each niche's state dot, last-
    toggled time, reason, and operator notes. An absent table (older DB) yields
    {} so the page degrades to 'all enabled'."""
    rows = _q(path, "SELECT * FROM niche_status")
    out: dict = {}
    for r in rows:
        d = dict(r)
        d["enabled"] = bool(d.get("enabled"))
        out[d["niche"]] = d
    return out


def get_player_handle(path: str, display_name: str) -> Optional[dict]:
    """Cached player resolution (handle + ratings) for subject context on the
    prediction-detail page. None if never resolved. Chess-flavored but harmless
    for other niches (just returns nothing)."""
    if not display_name:
        return None
    rows = _q(path, "SELECT * FROM player_handles WHERE "
              "LOWER(display_name) = LOWER(?) LIMIT 1", (display_name,))
    return dict(rows[0]) if rows else None


def _decision_dict(row: sqlite3.Row) -> dict:
    """Parse a market_decisions row's JSON columns for template use."""
    d = dict(row)
    d["confidence_components"] = _parse_meta(d.get("confidence_components_json"))
    d["market_state"] = _parse_meta(d.get("market_state_at_decision_json"))
    for raw, key in (("evidence_used_json", "evidence_used"),
                     ("web_search_calls_json", "web_search_calls"),
                     ("data_wishlist_json", "data_wishlist"),
                     ("key_points_json", "key_points"),
                     ("quant_flags_json", "quant_flags")):
        try:
            d[key] = json.loads(d.get(raw) or "[]")
        except (json.JSONDecodeError, ValueError):
            d[key] = []
    if d.get("correct") is not None:
        d["correct"] = bool(d["correct"])
    return d


def get_decisions_for_market(path: str, market_id: str) -> list[dict]:
    """Every committed decision on a market, newest first (Sprint 10 §A) — the
    Decisions panel on the prediction-detail page."""
    rows = _q(path, "SELECT * FROM market_decisions WHERE market_id = ? "
              "ORDER BY decided_at DESC, decision_id DESC", (market_id,))
    return [_decision_dict(r) for r in rows]


def get_web_searches_for_market(path: str, market_id: str,
                                limit: int = 50) -> list[dict]:
    """Web searches the AI made for a market, newest first (Sprint 10 §C3)."""
    rows = _q(path,
              "SELECT query, purpose, cache_hit, result_snippet, created_at_epoch "
              "FROM web_search_calls WHERE market_id = ? "
              "ORDER BY created_at_epoch DESC LIMIT ?",
              (market_id, int(max(1, limit))))
    out = []
    for r in rows:
        d = dict(r)
        d["cache_hit"] = bool(d.get("cache_hit"))
        out.append(d)
    return out


def get_web_search_activity(path: str, hours: float = 24.0) -> dict:
    """Per-purpose call counts, cache hit rate, and unique queries over the
    window (Sprint 10 §C4) — the AI Activity budget-tuning panel."""
    since = time.time() - hours * 3600.0
    rows = _q(path, "SELECT purpose, cache_hit, query FROM web_search_calls "
              "WHERE created_at_epoch >= ?", (since,))
    by_purpose: dict[str, dict] = {}
    cache_hits = 0
    queries: set[str] = set()
    for r in rows:
        slot = by_purpose.setdefault(r["purpose"], {"calls": 0, "cache_hits": 0})
        slot["calls"] += 1
        if r["cache_hit"]:
            slot["cache_hits"] += 1
            cache_hits += 1
        if r["query"]:
            queries.add(str(r["query"]).lower().strip())
    total = sum(s["calls"] for s in by_purpose.values())
    return {
        "by_purpose": by_purpose,
        "total_calls": total,
        "cache_hits": cache_hits,
        "cache_hit_rate": round(cache_hits / total, 4) if total else None,
        "unique_queries": len(queries),
    }


def get_settled_decisions(path: str, niche: str, limit: int = 100) -> list[dict]:
    """Resolved decisions for a niche joined to their market title (Sprint 10 §A)
    — the niche-detail Settled tab. Newest-resolved first."""
    rows = _q(path,
              "SELECT md.*, d.title FROM market_decisions md "
              "LEFT JOIN discovered_markets d ON d.market_id = md.market_id "
              "WHERE md.niche = ? AND md.resolved_at IS NOT NULL "
              "ORDER BY md.resolved_at DESC LIMIT ?",
              (niche, int(max(1, limit))))
    return [_decision_dict(r) for r in rows]


def get_track_record(path: str) -> list[dict]:
    """Per (niche, quant_model) track-record summary (Sprint 10 §A): decisions
    made, resolved count, win rate, average Brier, a rolling-Brier series, and
    the best/worst resolved calls. Drives the /track-record page."""
    rows = _q(path, "SELECT * FROM market_decisions ORDER BY decided_at ASC")
    decisions = [_decision_dict(r) for r in rows]
    groups: dict[tuple, list[dict]] = {}
    for d in decisions:
        groups.setdefault((d.get("niche") or "—",
                           d.get("quant_model") or "—"), []).append(d)

    out = []
    for (niche, model), items in groups.items():
        resolved = [d for d in items if d.get("resolved_at")]
        wins = sum(1 for d in resolved if d.get("correct"))
        briers = [d["brier_contribution"] for d in resolved
                  if d.get("brier_contribution") is not None]
        # Rolling (cumulative) Brier across resolved decisions, in resolve order.
        rolling: list[float] = []
        running = 0.0
        res_sorted = sorted(
            (d for d in resolved if d.get("brier_contribution") is not None),
            key=lambda d: d.get("resolved_at") or "")
        for i, d in enumerate(res_sorted, 1):
            running += d["brier_contribution"]
            rolling.append(round(running / i, 4))
        best = sorted((d for d in resolved if d.get("correct")),
                      key=lambda d: d.get("brier_contribution") or 1.0)[:5]
        worst = sorted((d for d in resolved if d.get("correct") is False),
                       key=lambda d: d.get("brier_contribution") or 0.0,
                       reverse=True)[:5]
        out.append({
            "niche": niche,
            "model": model,
            "total": len(items),
            "resolved": len(resolved),
            "wins": wins,
            "win_rate": (wins / len(resolved)) if resolved else None,
            "avg_brier": round(sum(briers) / len(briers), 4) if briers else None,
            "rolling": rolling,
            "best": best,
            "worst": worst,
        })
    out.sort(key=lambda g: (g["niche"], g["model"]))
    return out


def get_standing_decision(path: str, market_id: str) -> Optional[dict]:
    """The bot's CURRENT standing decision on a market (Sprint 11): the most
    recent committed snapshot, resolved or not. None when none committed yet."""
    rows = _q(path, "SELECT * FROM market_decisions WHERE market_id = ? "
              "ORDER BY decided_at DESC, decision_id DESC LIMIT 1", (market_id,))
    return _decision_dict(rows[0]) if rows else None


def get_standing_decisions_by_market(path: str, niche: str) -> dict:
    """Latest standing decision per market for a niche, keyed by market_id — the
    Followed tab's DECISION column (Sprint 11). One pass: the newest decision per
    market wins (rows arrive newest-first)."""
    rows = _q(path, "SELECT * FROM market_decisions WHERE niche = ? "
              "ORDER BY decided_at DESC, decision_id DESC", (niche,))
    out: dict[str, dict] = {}
    for r in rows:
        mid = r["market_id"]
        if mid not in out:
            out[mid] = _decision_dict(r)
    return out


def _startup_audit_dict(row: sqlite3.Row) -> dict:
    d = dict(row)
    for raw, key in (("step_1_capabilities_json", "step_1_capabilities"),
                     ("step_2_data_sources_json", "step_2_data_sources"),
                     ("step_3_portfolio_json", "step_3_portfolio"),
                     ("step_4_decisions_json", "step_4_decisions"),
                     ("step_5_audit_prime_json", "step_5_audit_prime")):
        d[key] = _parse_meta(d.get(raw))
    return d


def get_startup_audits(path: str, limit: int = 50) -> list[dict]:
    """Every startup ritual the bot has run, newest first (Sprint 11)."""
    rows = _q(path, "SELECT * FROM startup_audits ORDER BY startup_id DESC "
              "LIMIT ?", (int(max(1, limit)),))
    return [_startup_audit_dict(r) for r in rows]


def get_startup_audit(path: str, startup_id: int) -> Optional[dict]:
    rows = _q(path, "SELECT * FROM startup_audits WHERE startup_id = ? LIMIT 1",
              (int(startup_id),))
    return _startup_audit_dict(rows[0]) if rows else None


def get_latest_startup_audit(path: str) -> Optional[dict]:
    """The most recent startup ritual — the home hero's STARTUP indicator."""
    rows = _q(path, "SELECT * FROM startup_audits ORDER BY startup_id DESC "
              "LIMIT 1")
    return _startup_audit_dict(rows[0]) if rows else None


def get_portfolio_rotations(path: str, limit: int = 50) -> list[dict]:
    """Recent portfolio rotations (startup + mid-session), newest first."""
    rows = _q(path, "SELECT * FROM portfolio_rotations "
              "ORDER BY occurred_at DESC, rotation_id DESC LIMIT ?",
              (int(max(1, limit)),))
    return [dict(r) for r in rows]


def get_system_state(path: str, key: str = "dashboard_pulse") -> Optional[dict]:
    """The orchestrator's latest liveness snapshot (None if it hasn't written
    one yet — i.e. the bot has never run against this database)."""
    rows = _q(path, "SELECT value_json FROM system_state WHERE key = ? LIMIT 1",
              (key,))
    if not rows:
        return None
    try:
        return json.loads(rows[0]["value_json"] or "{}")
    except (json.JSONDecodeError, ValueError):
        return None


def get_liveness_pulse_epoch(path: str) -> float:
    """Epoch of the process-liveness heartbeat (``system_state.liveness_pulse``),
    or 0.0 if absent. Written every ~10s by a dedicated daemon thread that's
    independent of the single scheduler thread, so it stays fresh even while a
    long startup ritual or scan blocks the work thread. This is the authoritative
    'the process is up' signal; the phase epoch separately shows work progress."""
    snap = get_system_state(path, "liveness_pulse") or {}
    try:
        return float(snap.get("pulse_at") or 0.0)
    except (ValueError, TypeError):
        return 0.0


def get_orchestrator_pulse_epoch(path: str) -> float:
    """Epoch of the orchestrator's most recent phase heartbeat
    (``orchestrator_state.last_updated_at``), or 0.0 when the row/table is
    absent. A second liveness signal alongside the dashboard snapshot's
    ``pulse_at``: it stays fresh per-market through a long scan cycle (when the
    single scheduler thread is blocked and can't write the snapshot)."""
    rows = _q(path, "SELECT last_updated_at FROM orchestrator_state "
              "WHERE state_id = 1 LIMIT 1")
    if not rows:
        return 0.0
    val = rows[0]["last_updated_at"]
    if not val:
        return 0.0
    try:
        return float(calendar.timegm(
            time.strptime(str(val), "%Y-%m-%dT%H:%M:%SZ")))
    except (ValueError, TypeError):
        return 0.0
