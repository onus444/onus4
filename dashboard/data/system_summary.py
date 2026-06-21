"""System Summary export (Sprint 12 §B).

Produces a single, copy-pasteable, well-structured text snapshot of the bot's
current state — designed for sharing with a collaborator (including Claude) so
they have full context without screenshots.

Pure composition: every number comes from an EXISTING read-only reader
(``memory_reader``, ``ledger_reader``, ``improvements_reader``,
``calibration_reader``, ``activity_reader``). This module owns layout/formatting
only — it never re-derives a probability, Brier, or P&L. The output is plain text
(not JSON), optimized for human + LLM readability, with a content hash footer so
the same snapshot can be verified across recipients.
"""

from __future__ import annotations

import hashlib
import time

from core.timefmt import fmt_central, from_epoch, now_utc
from dashboard.data import calibration_reader as cal
from dashboard.data import improvements_reader as imp
from dashboard.data import memory_reader as mem

_RULE = "=" * 60


def _ago(epoch: float) -> str:
    """Compact 'Xm ago' / 'Xh ago' for a unix epoch (0 → 'never')."""
    if not epoch:
        return "never"
    delta = max(0.0, time.time() - float(epoch))
    if delta < 90:
        return f"{int(delta)}s ago"
    if delta < 3600:
        return f"{int(delta // 60)}m ago"
    if delta < 86400:
        return f"{int(delta // 3600)}h {int((delta % 3600) // 60)}m ago"
    return f"{int(delta // 86400)}d ago"


def _iso_ago(iso: str) -> str:
    if not iso:
        return "never"
    try:
        import calendar
        epoch = calendar.timegm(time.strptime(str(iso), "%Y-%m-%dT%H:%M:%SZ"))
        return _ago(epoch)
    except (ValueError, TypeError):
        return iso


def build_summary(memory_path: str, ledger_path: str,
                  snapshot: dict | None = None,
                  max_suggestions: int = 10, max_events: int = 20,
                  include_config: bool = True) -> dict:
    """Build the full summary. Returns ``{text, hash}`` — ``text`` is the rendered
    snapshot (without the trailing hash line) and ``hash`` is its content hash;
    the caller renders both. A fresh build every call (never cached) so a refresh
    captures the current state."""
    snapshot = snapshot or mem.get_system_state(memory_path) or {}
    niches = mem.get_known_niches(memory_path) or ["chess", "cs2"]
    startup = mem.get_latest_startup_audit(memory_path) or {}

    lines: list[str] = []
    lines += _header(snapshot, startup)
    lines += _capabilities(snapshot, startup, niches)
    lines += _portfolio(memory_path, snapshot, niches)
    lines += _track_record(memory_path, niches)
    lines += _calibration(memory_path)
    lines += _recent_activity(memory_path, ledger_path, max_events)
    lines += _suggestions(memory_path, max_suggestions)
    lines += _auditor_health(memory_path)
    lines += _last_startup(startup)
    if include_config:
        lines += _configuration(snapshot, startup)
    lines += ["", _RULE, "END SUMMARY", _RULE]

    text = "\n".join(lines)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    return {"text": text, "hash": digest}


def _section(title: str, body: list[str]) -> list[str]:
    return ["", _RULE, title, _RULE] + body


def _header(snapshot: dict, startup: dict) -> list[str]:
    generated = fmt_central(now_utc())
    pid = startup.get("process_pid")
    uptime = "unknown"
    started_iso = startup.get("started_at")
    if started_iso:
        uptime = _iso_ago(started_iso).replace(" ago", "")
    mode = snapshot.get("mode", "PAPER")
    venue = snapshot.get("venue", "paper")
    return [
        "ONUS4 SYSTEM SUMMARY",
        f"Generated: {generated}",
        f"Process PID: {pid if pid is not None else '—'} · "
        f"Uptime: {uptime} · Mode: {mode} · Venue: {venue}",
    ]


def _wrap_list(label: str, items: list[str], width: int = 40) -> list[str]:
    """Render 'label: a, b, c' wrapping the comma list under a hanging indent."""
    indent = " " * (len(label) + 2)
    if not items:
        return [f"{label}: —"]
    out, cur = [], items[0]
    for it in items[1:]:
        if len(cur) + len(it) + 2 > width:
            out.append(cur + ",")
            cur = it
        else:
            cur += ", " + it
    out.append(cur)
    first = f"{label}: {out[0]}"
    rest = [indent + line for line in out[1:]]
    return [first] + rest


def _census_current(startup: dict) -> dict:
    """The capability census the startup ritual persists. Step 1 wraps the raw
    census under ``current`` (alongside ``deltas_added`` / ``summary``); older or
    test-fixture rows may store it flat. Resolve to whichever holds the fields."""
    census = startup.get("step_1_capabilities") or {}
    return census.get("current") or census


def _capabilities(snapshot: dict, startup: dict, niches: list[str]) -> list[str]:
    census = _census_current(startup)
    health = startup.get("step_2_data_sources") or {}
    models_by_niche = census.get("models_by_niche") or {}
    models = sorted({m for ms in models_by_niche.values() for m in (ms or [])})
    healthy = sorted(name for name, h in health.items()
                     if isinstance(h, dict) and h.get("status") == "healthy")
    if not healthy:
        healthy = sorted(census.get("data_sources") or [])
    ai_on = census.get("ai_orchestrator_enabled")
    web_on = census.get("web_search_enabled")
    credits = (census.get("anthropic_credits_available") or {})
    cred_status = credits.get("status", "unknown")
    body = []
    body += _wrap_list("Niches", list(niches))
    body += _wrap_list(f"Models ({len(models)})", models)
    body += _wrap_list("Data sources (healthy)", healthy)
    body.append(f"AI orchestrator: {'enabled' if ai_on else 'disabled'}")
    body.append(f"Web search: {'enabled' if web_on else 'disabled'}")
    body.append(f"Anthropic credits: {cred_status}")
    return _section("CAPABILITIES", body)


def _portfolio(memory_path: str, snapshot: dict, niches: list[str]) -> list[str]:
    last_scans = snapshot.get("last_scans", {}) or {}
    body: list[str] = []
    for niche in niches:
        ov = mem.get_niche_overview(memory_path, niche)
        body.append(f"{niche}:")
        body.append(f"  watching:  {ov.get('watching', 0)}")
        body.append(f"  followed:  {ov.get('followed', 0)}")
        body.append(f"  settled:   {ov.get('settled_today', 0)} today")
        body.append(f"  last scan: {_ago(last_scans.get(niche))}")
        followed = mem.get_followed_markets(memory_path, niche)
        decisions = mem.get_standing_decisions_by_market(memory_path, niche)
        if followed:
            body.append("  followed_markets:")
            for m in followed[:15]:
                mid = m.get("market_id")
                d = decisions.get(mid) or {}
                dir_ = d.get("direction", "—")
                prob = d.get("probability")
                prob_s = f"{prob:.1%}" if prob is not None else "—"
                origin = d.get("origin", "—")
                body.append(f"    - {mid} · {dir_} {prob_s} · {origin}")
        body.append("")
    return _section("PORTFOLIO (per niche)", body[:-1] if body else body)


def _track_record(memory_path: str, niches: list[str]) -> list[str]:
    groups = mem.get_track_record(memory_path)
    by_niche: dict[str, list[dict]] = {}
    for g in groups:
        by_niche.setdefault(g.get("niche") or "—", []).append(g)
    body: list[str] = []
    for niche in niches:
        gs = by_niche.get(niche, [])
        resolved = sum(g.get("resolved", 0) for g in gs)
        wins = sum(g.get("wins", 0) for g in gs)
        if not resolved:
            body.append(f"{niche}: no settled markets yet")
            continue
        briers = [g["avg_brier"] for g in gs if g.get("avg_brier") is not None]
        avg_brier = round(sum(briers) / len(briers), 4) if briers else None
        body.append(f"{niche}:")
        body.append(f"  settled total: {resolved}")
        pct = f"{wins / resolved:.0%}" if resolved else "—"
        body.append(f"  correct: {wins} ({pct})")
        body.append(f"  brier:   {avg_brier if avg_brier is not None else '—'}")
    return _section("TRACK RECORD", body)


def _calibration(memory_path: str) -> list[str]:
    combos = cal.get_model_combos(memory_path, min_samples=1)
    body: list[str] = []
    for c in combos[:20]:
        s = cal.get_model_summary(memory_path, c["niche"], c["model_name"],
                                  c["market_type"])
        ai_total = s["ai_helped"] + s["ai_hurt"]
        body.append(f"{c['niche']} · {c['model_name']} · {c['market_type']}:")
        body.append(
            f"  n={s['samples']} · Brier {s['brier']} · "
            f"log loss {s['log_loss']} · AI hurt {s['ai_hurt']}/{ai_total}")
    if not body:
        body = ["no rolling calibration samples yet"]
    return _section("CALIBRATION (rolling)", body)


def _recent_activity(memory_path: str, ledger_path: str,
                     max_events: int) -> list[str]:
    from dashboard.data import activity_reader as act
    events = act.get_recent_events(memory_path, ledger_path, since_minutes=60,
                                   limit=max_events)
    body = [f"{e['at']} · {e['text']}" for e in events[:max_events]]
    if not body:
        body = ["no activity in the last hour"]
    return _section("RECENT ACTIVITY (last hour)", body)


def _suggestions(memory_path: str, max_suggestions: int) -> list[str]:
    rows = imp.get_suggestions(memory_path, status="open", limit=max_suggestions)
    body: list[str] = []
    for s in rows[:max_suggestions]:
        scope = s.get("affected_module") or s.get("affected_niche") or "cross"
        resurf = s.get("times_resurfaced") or 0
        head = (f"S{s.get('severity')} {s.get('category', ''):<8} · "
                f"{s.get('affected_niche') or 'cross'} · {scope} "
                f"({s.get('status')}, resurfaced {resurf}×)")
        body.append(head)
        body.append(f"              {s.get('title', '')}")
        if s.get("fixed_in_commit"):
            body.append(f"              [fixed_in_commit: {s['fixed_in_commit']}]")
        body.append("")
    if not body:
        body = ["no open suggestions — queue is clean"]
    elif body and body[-1] == "":
        body = body[:-1]
    return _section(
        f"OPEN IMPROVEMENT SUGGESTIONS (top {max_suggestions} by severity)", body)


def _auditor_health(memory_path: str) -> list[str]:
    last = imp.get_last_audit(memory_path)
    history = imp.get_audit_history(memory_path, limit=500)
    cutoff = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 86400))
    last24 = [h for h in history if (h.get("completed_at") or "") >= cutoff]
    cycles = len(last24)
    new24 = sum(int(h.get("new_suggestions") or 0) for h in last24)
    resurf24 = sum(int(h.get("resurfaced") or 0) for h in last24)
    by_auditor, by_operator = _obsolete_split(memory_path)
    body = [
        f"Last audit: {_iso_ago(last.get('completed_at')) if last else 'never'}",
        f"Cycles in last 24h: {cycles}",
        f"New suggestions in last 24h: {new24}",
        f"Resurfaced (24h): {resurf24}",
        f"Obsoleted by auditor: {by_auditor}",
        f"Obsoleted manually: {by_operator}",
    ]
    return _section("AUDITOR HEALTH", body)


def _obsolete_split(memory_path: str) -> tuple[int, int]:
    """Count obsolete suggestions by who closed them (auditor vs operator)."""
    rows = imp.get_suggestions(memory_path, status="obsolete", limit=1000)
    auditor = sum(1 for r in rows if (r.get("obsoleted_by") or "") == "auditor")
    operator = sum(1 for r in rows if (r.get("obsoleted_by") or "") == "operator")
    return auditor, operator


def _last_startup(startup: dict) -> list[str]:
    if not startup:
        return _section("LAST STARTUP RITUAL", ["no startup ritual recorded yet"])
    started = startup.get("started_at")
    when = "—"
    if started:
        try:
            import calendar
            epoch = calendar.timegm(time.strptime(str(started),
                                                  "%Y-%m-%dT%H:%M:%SZ"))
            when = f"{fmt_central(from_epoch(epoch))} ({_ago(epoch)})"
        except (ValueError, TypeError):
            when = str(started)
    dur = startup.get("duration_seconds")
    step1 = startup.get("step_1_capabilities") or {}
    step3 = startup.get("step_3_portfolio") or {}
    step4 = startup.get("step_4_decisions") or {}
    gained = len(step1.get("deltas_added") or step1.get("gained") or [])
    lost = len(step1.get("deltas_removed") or step1.get("lost") or [])
    body = [
        f"Startup #{startup.get('startup_id', '?')} at {when}",
        f"Duration: {dur:.1f}s" if isinstance(dur, (int, float)) else "Duration: —",
        f"Capabilities gained: {gained}   lost: {lost}",
        f"Portfolio: kept {len(step3.get('kept', []) or [])}, "
        f"unfollowed {len(step3.get('unfollowed', []) or [])}, "
        f"added {len(step3.get('added', []) or [])}",
        f"Decisions made: {len(step4.get('decisions_made', []) or [])}   "
        f"skipped: {len(step4.get('decisions_skipped', []) or [])}",
    ]
    return _section("LAST STARTUP RITUAL", body)


def _configuration(snapshot: dict, startup: dict) -> list[str]:
    """A best-effort config snapshot from the orchestrator's published state.
    The dashboard process has no GlobalConfig object, so this reflects the live
    values the orchestrator publishes (audit cadence, web-search flag) rather
    than re-importing the config module."""
    census = _census_current(startup)
    audit_hour = snapshot.get("audit_daily_run_hour_ct")
    web_on = census.get("web_search_enabled")
    body = [
        f"audit_schedule:             nightly (hour {audit_hour} CT)"
        if audit_hour is not None else "audit_schedule:             nightly",
        f"web_search_enabled:         {web_on}",
        f"mode:                       {snapshot.get('mode', 'PAPER')}",
        f"venue:                      {snapshot.get('venue', 'paper')}",
        f"paused:                     {bool(snapshot.get('paused'))}",
    ]
    return _section("CONFIGURATION SNAPSHOT", body)
