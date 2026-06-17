"""Read-only data layer for the Live Activity page (Sprint 12 §A).

This module is the ONLY place that joins data across tables for the activity
view: it stitches the orchestrator's published phase, a unified recent-event
timeline (predictions, decisions, web searches, settlements, rotations, audits,
errors, AI calls), and windowed rollups into the small dicts the routes and
templates render. Routes/templates never query tables themselves.

Store-only and read-only by construction: every query goes through ``ro_connect``
(memory) or the ledger reader (ledger). No engine, audit, or niche imports — and
no niche-name branches, so a third niche flows through unchanged.
"""

from __future__ import annotations

import calendar
import logging
import sqlite3
import time
from typing import Optional

from dashboard.data._conn import ro_connect

log = logging.getLogger(__name__)


def _q(path: str, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    """Read-only query; an absent table (older DB) yields []."""
    try:
        with ro_connect(path) as conn:
            return conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        log.warning("activity_reader query failed: %s", exc)
        return []


def _iso_to_epoch(iso) -> float:
    """Epoch for an ISO ``%Y-%m-%dT%H:%M:%SZ`` (UTC) timestamp; 0.0 if unparseable
    (or already numeric)."""
    if iso is None or iso == "":
        return 0.0
    if isinstance(iso, (int, float)):
        return float(iso)
    try:
        return float(calendar.timegm(
            time.strptime(str(iso), "%Y-%m-%dT%H:%M:%SZ")))
    except (ValueError, TypeError):
        return 0.0


# Per-phase display metadata: a human label template and a status color. The
# label is finished by the route/template with the phase detail; this keeps the
# vocabulary in one place without any niche knowledge.
_PHASE_META = {
    "starting":             ("starting up",        "amber"),
    "idle":                 ("idle",               "green"),
    "scanning":             ("scanning",           "green"),
    "auditing":             ("auditing",           "blue"),
    "settling":             ("settling markets",   "blue"),
    "committing_decisions": ("committing decisions", "blue"),
    "startup_ritual":       ("startup ritual",     "amber"),
}


def get_current_phase(path: str) -> dict:
    """The orchestrator's published phase (Section 1). Reads the single-row
    ``orchestrator_state`` table the orchestrator updates on every transition.
    Returns a dict with the raw phase, a display label, a status color, a
    one-line summary built from the phase detail, and the age of the phase."""
    rows = _q(path, "SELECT * FROM orchestrator_state WHERE state_id = 1 LIMIT 1")
    if not rows:
        return {"phase": "unknown", "label": "no orchestrator state yet",
                "color": "red", "detail": {}, "summary": "",
                "phase_started_at": None, "last_updated_at": None,
                "started_epoch": 0.0, "age_seconds": None, "stale": True}
    d = dict(rows[0])
    import json
    try:
        detail = json.loads(d.get("phase_detail_json") or "{}")
    except (ValueError, TypeError):
        detail = {}
    phase = d.get("phase") or "unknown"
    label, color = _PHASE_META.get(phase, (phase.replace("_", " "), "blue"))
    started = _iso_to_epoch(d.get("phase_started_at"))
    updated = _iso_to_epoch(d.get("last_updated_at"))
    # If the orchestrator hasn't heartbeated the phase in a while it's likely
    # down — surface that rather than a confidently-wrong "scanning".
    age = max(0.0, time.time() - updated) if updated else None
    stale = age is not None and age > 180
    return {
        "phase": phase,
        "label": label,
        "color": "red" if stale else color,
        "detail": detail,
        "summary": _phase_summary(phase, detail),
        "phase_started_at": d.get("phase_started_at"),
        "last_updated_at": d.get("last_updated_at"),
        "started_epoch": started,
        "age_seconds": (None if started == 0.0
                        else max(0.0, time.time() - started)),
        "stale": stale,
    }


def _phase_summary(phase: str, detail: dict) -> str:
    """A short human description of the current phase from its detail blob.
    Niche-agnostic: it reads whatever generic keys the orchestrator published."""
    if not detail:
        return ""
    niche = detail.get("niche")
    if phase == "scanning" and niche:
        bits = [f"niche {niche}"]
        if detail.get("queued") is not None:
            bits.append(f"{detail['queued']} queued")
        if detail.get("processing"):
            bits.append(f"processing {detail['processing']}")
        return " · ".join(bits)
    if phase == "idle" and detail.get("interval_seconds"):
        return f"next scan cycle ~{int(detail['interval_seconds']) // 60}m"
    if phase == "startup_ritual":
        step = detail.get("step")
        done, total = detail.get("done"), detail.get("total")
        if step and done is not None and total:
            return f"{step} ({done}/{total})"
        if step:
            return f"step: {step}"
    return " · ".join(f"{k}={v}" for k, v in detail.items())


# --------------------------------------------------------------- event stream
def get_recent_events(path: str, ledger_path: Optional[str] = None,
                      since_minutes: int = 5, limit: int = 200) -> list[dict]:
    """A unified, newest-first timeline of the last ``since_minutes`` (Section 2),
    aggregated across the memory tables (and the ledger for AI calls). Each event
    is ``{at, at_epoch, type, icon, color, text, link}``."""
    cutoff = time.time() - max(1, since_minutes) * 60.0
    events: list[dict] = []
    events += _prediction_events(path, cutoff)
    events += _decision_events(path, cutoff)
    events += _settlement_events(path, cutoff)
    events += _web_search_events(path, cutoff)
    events += _rotation_events(path, cutoff)
    events += _audit_events(path, cutoff)
    events += _error_events(path, cutoff)
    if ledger_path:
        events += _ai_call_events(ledger_path, cutoff)
    events = [e for e in events if e["at_epoch"] >= cutoff]
    events.sort(key=lambda e: e["at_epoch"], reverse=True)
    return events[:limit]


def _ev(at_epoch: float, kind: str, icon: str, color: str, text: str,
        link: Optional[str] = None) -> dict:
    return {"at_epoch": at_epoch,
            "at": time.strftime("%H:%M:%S", time.localtime(at_epoch))
            if at_epoch else "--:--:--",
            "type": kind, "icon": icon, "color": color, "text": text,
            "link": link}


def _prediction_events(path: str, cutoff: float) -> list[dict]:
    iso_cut = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(cutoff))
    rows = _q(path, "SELECT market_id, niche, ai_adjusted_prob, model_prob, "
              "decision, predicted_at FROM market_predictions "
              "WHERE predicted_at >= ? ORDER BY predicted_at DESC LIMIT 300",
              (iso_cut,))
    out = []
    for r in rows:
        prob = r["ai_adjusted_prob"]
        if prob is None:
            prob = r["model_prob"]
        prob_s = f"{prob:.2f}" if prob is not None else "—"
        out.append(_ev(
            _iso_to_epoch(r["predicted_at"]), "prediction", "◆", "blue",
            f"{r['niche']} prediction {r['market_id']} p={prob_s}"
            + (f" · {r['decision']}" if r["decision"] else ""),
            f"/predictions/{r['market_id']}"))
    return out


def _decision_events(path: str, cutoff: float) -> list[dict]:
    iso_cut = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(cutoff))
    rows = _q(path, "SELECT market_id, niche, direction, probability, decided_at "
              "FROM market_decisions WHERE decided_at >= ? "
              "ORDER BY decided_at DESC LIMIT 200", (iso_cut,))
    out = []
    for r in rows:
        out.append(_ev(
            _iso_to_epoch(r["decided_at"]), "decision", "✔", "purple",
            f"{r['niche']} decision {r['market_id']} "
            f"{r['direction']} {float(r['probability']):.0%}",
            f"/predictions/{r['market_id']}"))
    return out


def _settlement_events(path: str, cutoff: float) -> list[dict]:
    iso_cut = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(cutoff))
    rows = _q(path, "SELECT market_id, niche, direction, resolved_outcome, "
              "correct, resolved_at FROM market_decisions "
              "WHERE resolved_at >= ? ORDER BY resolved_at DESC LIMIT 200",
              (iso_cut,))
    out = []
    for r in rows:
        correct = bool(r["correct"])
        verdict = "correct" if correct else "wrong"
        out.append(_ev(
            _iso_to_epoch(r["resolved_at"]), "settlement",
            "✓" if correct else "✗", "green" if correct else "red",
            f"{r['niche']} settled {r['market_id']} {r['resolved_outcome']} "
            f"(bot {r['direction']}, {verdict})",
            f"/predictions/{r['market_id']}"))
    return out


def _web_search_events(path: str, cutoff: float) -> list[dict]:
    rows = _q(path, "SELECT market_id, query, purpose, cache_hit, "
              "created_at_epoch FROM web_search_calls "
              "WHERE created_at_epoch >= ? ORDER BY created_at_epoch DESC "
              "LIMIT 200", (cutoff,))
    out = []
    for r in rows:
        hit = "cache hit" if r["cache_hit"] else "fresh"
        out.append(_ev(
            float(r["created_at_epoch"] or 0.0), "web_search", "⌕", "muted",
            f"search [{r['purpose']}] \"{(r['query'] or '')[:60]}\" ({hit})",
            f"/predictions/{r['market_id']}" if r["market_id"] else "/ai"))
    return out


def _rotation_events(path: str, cutoff: float) -> list[dict]:
    iso_cut = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(cutoff))
    rows = _q(path, "SELECT niche, dropped_market_id, added_market_id, "
              "rationale, occurred_at FROM portfolio_rotations "
              "WHERE occurred_at >= ? ORDER BY occurred_at DESC LIMIT 100",
              (iso_cut,))
    out = []
    for r in rows:
        text = f"{r['niche']} rotation"
        if r["dropped_market_id"]:
            text += f" · dropped {r['dropped_market_id']}"
        if r["added_market_id"]:
            text += f" · added {r['added_market_id']}"
        out.append(_ev(_iso_to_epoch(r["occurred_at"]), "rotation", "⇄",
                       "amber", text, "/startup-audits"))
    return out


def _audit_events(path: str, cutoff: float) -> list[dict]:
    iso_cut = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(cutoff))
    rows = _q(path, "SELECT completed_at, sample_size, new_suggestions, "
              "resurfaced, obsoleted FROM audit_history "
              "WHERE completed_at >= ? ORDER BY audit_id DESC LIMIT 50",
              (iso_cut,))
    out = []
    for r in rows:
        out.append(_ev(
            _iso_to_epoch(r["completed_at"]), "audit", "⚙", "blue",
            f"audit cycle: {r['new_suggestions'] or 0} new, "
            f"{r['resurfaced'] or 0} resurfaced, {r['obsoleted'] or 0} obsoleted "
            f"(sampled {r['sample_size'] or 0})", "/improvements"))
    return out


def _error_events(path: str, cutoff: float) -> list[dict]:
    iso_cut = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(cutoff))
    rows = _q(path, "SELECT occurred_at, severity, module, message FROM "
              "recent_errors WHERE occurred_at >= ? "
              "ORDER BY error_id DESC LIMIT 100", (iso_cut,))
    out = []
    for r in rows:
        sev = (r["severity"] or "warning").lower()
        out.append(_ev(
            _iso_to_epoch(r["occurred_at"]), sev,
            "✗" if sev == "error" else "⚠",
            "red" if sev == "error" else "amber",
            f"{sev}: {r['module']} — {(r['message'] or '')[:120]}"))
    return out


def _ai_call_events(ledger_path: str, cutoff: float) -> list[dict]:
    rows = _q(ledger_path, "SELECT prediction_id, model, error, created_at "
              "FROM ai_adjustments WHERE created_at >= ? "
              "ORDER BY created_at DESC LIMIT 200", (cutoff,))
    out = []
    for r in rows:
        failed = bool((r["error"] or "").strip())
        out.append(_ev(
            float(r["created_at"] or 0.0), "ai_call",
            "✗" if failed else "✦", "red" if failed else "blue",
            f"AI call ({r['model'] or 'model'}) "
            + ("FAILED: " + (r["error"] or "")[:80] if failed else "ok")))
    return out


# --------------------------------------------------------------------- rollup
def get_rollup(path: str, ledger_path: Optional[str] = None,
               window_hours: int = 1, snapshot: Optional[dict] = None) -> dict:
    """Aggregated stats over ``window_hours`` (Sections 3 and 4). Counts are
    derived store-side; AI spend comes from the orchestrator's budget snapshot
    (the exact daily figure) when supplied. The 24h window adds a few longer
    rollups (track-record delta, total cost)."""
    now = time.time()
    cutoff = now - max(1, window_hours) * 3600.0
    iso_cut = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(cutoff))

    predictions_by_niche = _count_by_niche(
        path, "market_predictions", "predicted_at", iso_cut)
    decisions = _scalar(path, "SELECT COUNT(*) FROM market_decisions "
                        "WHERE decided_at >= ?", (iso_cut,))
    resolved = _scalar(path, "SELECT COUNT(*) FROM market_decisions "
                       "WHERE resolved_at >= ?", (iso_cut,))
    rotations = _scalar(path, "SELECT COUNT(*) FROM portfolio_rotations "
                        "WHERE occurred_at >= ?", (iso_cut,))
    audit_cycles = _scalar(path, "SELECT COUNT(*) FROM audit_history "
                           "WHERE completed_at >= ?", (iso_cut,))
    new_suggestions = _suggestions_by_severity(path, iso_cut)
    web_search = _web_search_rollup(path, cutoff)
    errors = _errors_rollup(path, iso_cut)

    rollup = {
        "window_hours": window_hours,
        "predictions_by_niche": predictions_by_niche,
        "predictions_total": sum(predictions_by_niche.values()),
        "decisions_committed": decisions,
        "settlements_resolved": resolved,
        "portfolio_rotations": rotations,
        "audit_cycles": audit_cycles,
        "new_suggestions": new_suggestions,
        "web_search": web_search,
        "errors": errors,
        "ai_spend_usd": _ai_spend(snapshot, ledger_path, cutoff),
    }

    if window_hours >= 24:
        rollup["track_record_delta"] = _track_record_delta(path, iso_cut)
        rollup["total_cost_usd"] = _total_cost(snapshot, rollup["ai_spend_usd"])
        rollup["avg_scan_cycle_seconds"] = None  # not separately instrumented
    return rollup


def _scalar(path: str, sql: str, params: tuple = ()) -> int:
    rows = _q(path, sql, params)
    return int(rows[0][0]) if rows and rows[0][0] is not None else 0


def _count_by_niche(path: str, table: str, ts_col: str, iso_cut: str) -> dict:
    rows = _q(path, f"SELECT niche, COUNT(*) AS n FROM {table} "
              f"WHERE {ts_col} >= ? GROUP BY niche", (iso_cut,))
    return {r["niche"]: int(r["n"]) for r in rows if r["niche"]}


def _suggestions_by_severity(path: str, iso_cut: str) -> dict:
    rows = _q(path, "SELECT severity, COUNT(*) AS n FROM improvement_suggestions "
              "WHERE first_seen_at >= ? GROUP BY severity", (iso_cut,))
    by_sev = {s: 0 for s in range(1, 6)}
    for r in rows:
        try:
            by_sev[int(r["severity"])] = int(r["n"])
        except (TypeError, ValueError, KeyError):
            continue
    return {"by_severity": by_sev, "total": sum(by_sev.values())}


def _web_search_rollup(path: str, cutoff: float) -> dict:
    rows = _q(path, "SELECT purpose, cache_hit FROM web_search_calls "
              "WHERE created_at_epoch >= ?", (cutoff,))
    by_purpose: dict[str, dict] = {}
    cache_hits = 0
    for r in rows:
        slot = by_purpose.setdefault(r["purpose"], {"calls": 0, "cache_hits": 0})
        slot["calls"] += 1
        if r["cache_hit"]:
            slot["cache_hits"] += 1
            cache_hits += 1
    total = sum(s["calls"] for s in by_purpose.values())
    return {"by_purpose": by_purpose, "total_calls": total,
            "cache_hits": cache_hits}


def _errors_rollup(path: str, iso_cut: str) -> dict:
    rows = _q(path, "SELECT severity, COUNT(*) AS n FROM recent_errors "
              "WHERE occurred_at >= ? GROUP BY severity", (iso_cut,))
    out = {"warning": 0, "error": 0}
    for r in rows:
        out[(r["severity"] or "warning").lower()] = int(r["n"])
    return out


def _ai_spend(snapshot: Optional[dict], ledger_path: Optional[str],
              cutoff: float) -> Optional[float]:
    """Prefer the orchestrator's exact daily figure from the budget snapshot;
    else approximate from ledger AI-call volume."""
    if snapshot:
        budget = snapshot.get("llm_budget") or {}
        cost = budget.get("cost_today_usd")
        if cost is not None:
            return round(float(cost), 4)
    if ledger_path:
        n = _scalar(ledger_path, "SELECT COUNT(*) FROM ai_adjustments "
                    "WHERE created_at >= ?", (cutoff,))
        return round(n * 0.01, 4)
    return None


def _track_record_delta(path: str, iso_cut: str) -> dict:
    """Decisions made / resolved and the average Brier of decisions resolved in
    the window — the 'did the track record move' signal for the 24h rollup."""
    made = _scalar(path, "SELECT COUNT(*) FROM market_decisions "
                   "WHERE decided_at >= ?", (iso_cut,))
    rows = _q(path, "SELECT brier_contribution FROM market_decisions "
              "WHERE resolved_at >= ? AND brier_contribution IS NOT NULL",
              (iso_cut,))
    briers = [float(r["brier_contribution"]) for r in rows]
    return {
        "decisions_made": made,
        "decisions_resolved": len(briers),
        "avg_brier": round(sum(briers) / len(briers), 4) if briers else None,
    }


def _total_cost(snapshot: Optional[dict], ai_spend: Optional[float]
                ) -> Optional[float]:
    total = float(ai_spend or 0.0)
    if snapshot:
        audit = (snapshot.get("audit_budget") or {}).get("cost_today_usd")
        if audit is not None:
            total += float(audit)
    return round(total, 4)
