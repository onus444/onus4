"""Shared context builders for the routes.

These compose the read-only data layer into the small dicts the templates want
(the home hero, a niche card, the activity ticker). They contain layout/merge
logic only — every probability, Brier, and P&L number is produced upstream by
``store/`` and surfaced unchanged.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone

from dashboard.data import activity_reader as act
from dashboard.data import calibration_reader as cal
from dashboard.data import commands as cmd
from dashboard.data import ledger_reader as led
from dashboard.data import memory_reader as mem

# Fallback niche set when the memory DB is empty (the bot has never run).
_DEFAULT_NICHES = ["chess", "cs2", "mlb"]


def cfg(request):
    return request.app.state.cfg


def templates(request):
    return request.app.state.templates


def render(request, name: str, context: dict):
    """Render a template (request-first, the modern Starlette signature). The
    context still carries ``request`` for templates that reference it.

    ``nav_improvements`` (the open severity-4/5 suggestion count) is injected for
    every page so the top-nav badge is available everywhere without each route
    computing it. Best-effort — a missing/old DB yields 0."""
    context = {"request": request,
               "nav_improvements": _nav_improvements_count(request),
               **context}
    return templates(request).TemplateResponse(request, name, context)


def _nav_improvements_count(request) -> int:
    from dashboard.data import improvements_reader as imp
    try:
        return imp.get_high_severity_count(cfg(request).memory_path)
    except Exception:  # noqa: BLE001 — the nav badge must never break a page
        return 0


def _epoch(value):
    """Normalize a ledger epoch or memory ISO string to a float epoch."""
    if value is None or value == "":
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value)
    try:
        return float(s)
    except (ValueError, TypeError):
        pass
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except (ValueError, TypeError):
        return 0.0


def niche_names(c) -> list[str]:
    known = mem.get_known_niches(c.memory_path)
    return known or _DEFAULT_NICHES


def _pulse_dot(pulse_at: float) -> str:
    """green = fresh (<2m), amber = 2–10m, red = stale/never."""
    if not pulse_at:
        return "red"
    age = time.time() - pulse_at
    if age < 120:
        return "green"
    if age < 600:
        return "amber"
    return "red"


def _phase_progress(phase: dict) -> dict | None:
    """Numeric progress ``{done, total, pct}`` for a phase that reports it (the
    startup ritual's decision burst), or None. Drives the home progress bar so a
    long, healthy wake-up reads as visible progress, not a frozen screen."""
    detail = (phase or {}).get("detail") or {}
    done, total = detail.get("done"), detail.get("total")
    if not isinstance(done, int) or not isinstance(total, int) or total <= 0:
        return None
    return {"done": done, "total": total,
            "pct": max(0, min(100, round(100 * done / total)))}


def _guardian_dot(guardian: dict) -> str:
    if not guardian:
        return "amber"
    if guardian.get("kill_switch") or guardian.get("circuit_breaker_latched") \
            or guardian.get("daily_cap_hit") or guardian.get("weekly_cap_hit"):
        return "red"
    if guardian.get("circuit_breaker"):
        return "amber"
    return "green"


def build_hero(request) -> dict:
    """The top status bar. Runtime state (bankroll, mode, venue, guardian,
    budget, pause) comes from the orchestrator's snapshot; P&L is computed live
    from the ledger so it always agrees with ``cli.py report``."""
    c = cfg(request)
    snap = mem.get_system_state(c.memory_path) or {}
    guardian = snap.get("guardian", {}) or {}
    # Liveness = the freshest of three heartbeats: the dedicated daemon liveness
    # pulse (written every ~10s on its own thread — fresh even while a long
    # startup ritual or scan blocks the single work thread), the snapshot's
    # pulse_at (work thread, every 10s when free), and the orchestrator's phase
    # heartbeat (per-market during a scan/ritual). The daemon pulse is the
    # authoritative 'process is up' signal; the others corroborate progress.
    liveness_pulse = mem.get_liveness_pulse_epoch(c.memory_path)
    phase_pulse = mem.get_orchestrator_pulse_epoch(c.memory_path)
    pulse_at = max(float(snap.get("pulse_at") or 0.0), phase_pulse, liveness_pulse)
    # Current work phase (what the bot is doing right now, e.g. "startup ritual
    # (14/25)") — shown next to the pulse so a healthy long task reads as working,
    # not dead. Best-effort: a missing/old DB yields a benign 'unknown' phase.
    try:
        phase = act.get_current_phase(c.memory_path)
    except Exception:  # noqa: BLE001 — the hero must never break on phase read
        phase = {}
    phase_progress = _phase_progress(phase)
    bankroll = snap.get("cash")
    if bankroll is None:
        # No snapshot yet: anchor on the configured paper balance + realized P&L.
        bankroll = c.paper_starting_balance + led.realized_pnl(c.ledger_path)
    return {
        "startup": _startup_indicator(c),
        "mode": snap.get("mode", "PAPER"),
        "venue": snap.get("venue", "paper"),
        "bankroll": bankroll,
        "exposure": snap.get("exposure", led.open_exposure(c.ledger_path)),
        "day_pnl": led.get_pnl_today(c.ledger_path),
        "week_pnl": led.get_pnl_week(c.ledger_path),
        "guardian": guardian,
        "guardian_dot": _guardian_dot(guardian),
        "paused": bool(snap.get("paused")),
        "disabled_niches": snap.get("disabled_niches", []),
        "pulse_at": pulse_at,
        "pulse_dot": _pulse_dot(pulse_at),
        "phase": phase.get("phase"),
        "phase_label": phase.get("label"),
        "phase_summary": phase.get("summary"),
        "phase_progress": phase_progress,
        "llm_budget": snap.get("llm_budget", {}) or {},
        "has_snapshot": bool(snap) or pulse_at > 0,
    }


def _startup_indicator(c) -> dict | None:
    """The home hero's STARTUP chip (Sprint 11): when the last ritual ran and a
    compact 'N decisions made, M markets rotated' status. None until the first
    ritual fires."""
    audit = mem.get_latest_startup_audit(c.memory_path)
    if not audit:
        return None
    step3 = audit.get("step_3_portfolio") or {}
    step4 = audit.get("step_4_decisions") or {}
    decisions = len(step4.get("decisions_made", []) or [])
    rotated = (len(step3.get("unfollowed", []) or [])
               + len(step3.get("added", []) or []))
    return {
        "startup_id": audit.get("startup_id"),
        "started_at": audit.get("started_at"),
        "decisions_made": decisions,
        "markets_rotated": rotated,
        "summary": f"{decisions} decisions made, {rotated} markets rotated",
    }


def build_niche_card(request, niche: str) -> dict:
    c = cfg(request)
    overview = mem.get_niche_overview(c.memory_path, niche)
    snap = mem.get_system_state(c.memory_path) or {}
    last_scans = snap.get("last_scans", {}) or {}
    brier = cal.get_niche_brier(c.memory_path, niche)
    spark = cal.get_niche_brier_sparkline(c.memory_path, niche)
    since = time.time() - 86400
    bets_24h = sum(1 for b in led.get_recent_bets(c.ledger_path, limit=500)
                   if b.get("niche") == niche and _epoch(b.get("created_at")) >= since)
    return {
        **overview,
        "channel": f"onus4-{niche}",
        "models": led.get_niche_models(c.ledger_path, niche),
        "bets_24h": bets_24h,
        "brier": brier,
        "sparkline": spark,
        "disabled": niche in (snap.get("disabled_niches", []) or []),
        "last_scan": last_scans.get(niche),
        # Once the startup ritual has fired, an un-scanned niche reads "awaiting
        # first scan" rather than "not scanned yet" (Sprint 11 §B).
        "started_up": mem.get_latest_startup_audit(c.memory_path) is not None,
    }


def build_activity(request, limit: int = 10) -> list[dict]:
    """The recent-activity ticker: the most recent commands, settlements,
    bets, and Guardian events, merged newest-first."""
    c = cfg(request)
    events: list[dict] = []

    for r in cmd.get_recent_commands(c.memory_path, limit=limit):
        icon = {"applied": "✓", "failed": "✗", "rejected": "⚠",
                "pending": "…"}.get(r.get("status"), "·")
        events.append({
            "kind": "command", "color": "purple",
            "at": _epoch(r.get("applied_at") or r.get("issued_at")),
            "text": f"{icon} {r.get('command_type')} — {r.get('status')}"
                    + (f": {r.get('result_message')}" if r.get('result_message') else ""),
            "link": "/control",
        })
    for s in led.get_recent_settlements(c.ledger_path, limit=limit):
        events.append({
            "kind": "settlement",
            "color": "green" if s.get("correct") else "red",
            "at": _epoch(s.get("settled_at")),
            "text": f"settled {'YES' if s.get('outcome_yes') else 'NO'} "
                    f"{s.get('market_id')} — P&L ${s.get('pnl', 0):+.2f}",
            "link": f"/predictions/{s.get('market_id')}",
        })
    for b in led.get_recent_bets(c.ledger_path, limit=limit):
        events.append({
            "kind": "bet", "color": "blue", "at": _epoch(b.get("created_at")),
            "text": f"bet {b.get('side', '').upper()} {b.get('market_id')} "
                    f"— ${b.get('stake_usd', 0):.2f}",
            "link": f"/predictions/{b.get('market_id')}",
        })
    for g in led.get_guardian_events(c.ledger_path, limit=limit):
        events.append({
            "kind": "guardian", "color": "amber",
            "at": _epoch(g.get("created_at")),
            "text": f"guardian: {g.get('event_type')}", "link": "/control",
        })

    events.sort(key=lambda e: e["at"], reverse=True)
    return events[:limit]
