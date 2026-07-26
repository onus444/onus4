"""The weekly self-audit post — the engine's miss autopsy, for the operator.

Single responsibility: once a week per sport, turn the stored attribution
report + the week's settled rows into Discord embeds for the SYSTEM channel
(the ops channel, never the customer-facing marketing channels): the factor
scorecard with verdicts, the miss taxonomy, any earned trust cuts, and the
week's worst misses AUDITED ONE BY ONE — each named angle with the factors
that built it and what actually happened. This is the operator's improvement
feed; the site shows only the customer scorecard (``track_record.attribution``)
and never this level of engine detail.

Reads the report the nightly cycle stored and the settled-with-evidence rows;
writes only its own once-a-week dedup state. Deterministic by design: the
specifics (which angle, which factor, how far off) are the value — no
generated prose sits between the operator and the record.
"""

from __future__ import annotations

import datetime
import logging

from config import cfg_get

log = logging.getLogger(__name__)

# One sport's dedup state: {"last_date_ct": iso} of the last post.
STATE_KEY = "{sport}_autopsy_state"
_PERIOD_DAYS = 7
# The most misses one post audits — the worst first, never a wall.
_WORST = 8
_DESC_LIMIT = 3900          # Discord embed description cap, with headroom

_VERDICT_MARK = {"earning": "✅", "neutral": "➖", "unreliable": "⚠️"}
# Factor keys → short names for the miss lines (the report rows carry their
# own labels; this covers the raw evidence keys on each audited miss).
_SHORT = {"opponent_factor": "matchup", "usage_factor": "usage",
          "returning_factor": "returning", "blowout_minutes_factor": "blowout",
          "pace_factor": "pace", "rest_factor": "rest",
          "venue_factor": "venue", "steam_move": "steam",
          "opposing_pitcher_factor": "opp pitcher", "platoon_factor": "platoon",
          "park_factor": "park", "statcast_factor": "statcast",
          "pitch_mix_factor": "pitch mix", "umpire_factor": "umpire",
          "opponent_lineup_factor": "opp lineup",
          "game_script_factor": "game script"}


def due_autopsy(memory, config, now: float, *, sport: str,
                epoch=None) -> list[dict]:
    """The autopsy specs due this scan: a weekly two-embed post for the system
    channel, or []. Posts only when the sport HAS an attribution report with a
    settled sample; the week only counts as used when a post actually goes
    out. Never raises."""
    if memory is None or not cfg_get(config, f"{sport}_autopsy_enabled", True):
        return []
    try:
        system = memory.system
        key = STATE_KEY.format(sport=sport)
        from core.timefmt import from_epoch, to_central
        today = to_central(from_epoch(now)).date()
        last = (system.get_system_state(key) or {}).get("last_date_ct")
        if last and (today - datetime.date.fromisoformat(str(last))).days \
                < _PERIOD_DAYS:
            return []
        report = system.get_system_state(f"{sport}_attribution") or {}
        if not int(report.get("settled") or 0):
            return []                       # nothing settled yet — wait, free
        rows = memory.output_feed.settled_with_evidence(
            sport, epoch=epoch, limit=400)
        data_report = system.get_system_state(f"{sport}_data_audit") or None
        embeds = render_autopsy(sport, report, rows, today.isoformat(),
                                data_report=data_report)
        system.set_system_state(key, {"last_date_ct": today.isoformat()})
        return [{"embed": e, "system": True, "priority": None}
                for e in embeds]
    except Exception:  # noqa: BLE001 — the audit post never touches the scan
        log.exception("%s autopsy failed", sport)
        return []


def render_autopsy(sport: str, report: dict, rows: list[dict],
                   date_ct: str, data_report: dict | None = None
                   ) -> list[dict]:
    """The post itself (pure): embed 1 is the factor scorecard + miss taxonomy
    + earned trust cuts; embed 2 audits the week's worst misses one angle at a
    time; embed 3 (when the data audit has run) grades the RAW MATERIALS —
    the layer scorecard + the data wishlist. Always at least embed 1."""
    tag = sport.upper()
    embeds = [{"title": f"🔬 {tag} weekly self-audit — {date_ct}",
               "description": _scorecard(report)[:_DESC_LIMIT]}]
    worst = _worst_misses(rows, date_ct)
    if worst:
        embeds.append({
            "title": f"🔬 {tag} — the week's worst misses, audited",
            "description": "\n\n".join(worst)[:_DESC_LIMIT]})
    data = _data_section(data_report)
    if data:
        embeds.append({
            "title": f"🔬 {tag} — data audit (which layers earn their keep)",
            "description": data[:_DESC_LIMIT]})
    return embeds


# ------------------------------------------------------------- the scorecard

def _scorecard(report: dict) -> str:
    lines = [f"Settled sample: {int(report.get('settled') or 0)} angle(s)"
             + (f" · epoch {report['epoch']}" if report.get("epoch") else "")]
    factors = list(report.get("factors") or [])
    if factors:
        lines.append("\n**Factor scorecard** (call hit rate vs our own "
                     "forecast, where the factor fired):")
        for f in factors:
            mark = _VERDICT_MARK.get(f.get("verdict"), "•")
            verdict = f.get("verdict") or "small sample"
            lines.append(
                f"{mark} {f.get('label')}: {_pct(f.get('realized'))} realized"
                f" vs {_pct(f.get('predicted'))} forecast "
                f"({_signed_pct(f.get('gap'))}) on {f.get('n')} — {verdict}")
    else:
        lines.append("No factor has fired on a settled angle yet.")
    m = report.get("misses") or {}
    if int(m.get("n") or 0):
        lines.append(
            f"\n**Miss taxonomy** ({m['n']} misses): "
            f"{m.get('projection_misses', 0)} projection (our number was on "
            f"the wrong side) vs {m.get('line_misses', 0)} line (right side, "
            f"call still lost) · {m.get('near_misses', 0)} near "
            f"(≤1 off) vs {m.get('blowout_misses', 0)} blowout (≥3 off)")
    damp = report.get("dampeners") or {}
    if damp:
        cuts = ", ".join(f"{_SHORT.get(k, k)} ×{v}"
                         for k, v in sorted(damp.items()))
        lines.append(f"\n**Trust cuts earned**: {cuts} — applied only when "
                     "the sport's feedback dial is ON.")
    return "\n".join(lines)


# ------------------------------------------------------------ the data audit

_LAYER_MARK = {"load_bearing": "✅", "neutral": "➖", "inert": "🗑️"}
# A wishlist line needs the miss-missing rate to beat the hit-missing rate by
# at least this much to be worth the operator's attention.
_WISHLIST_GAP = 0.10


def _data_section(data_report: dict | None) -> str | None:
    """The layer scorecard + wishlist from the stored ``{sport}_data_audit``
    report — None when the audit hasn't run or graded nothing."""
    layers = list((data_report or {}).get("layers") or [])
    if not layers:
        return None
    lines = ["**Layer scorecard** (call hit rate WITH the layer vs WITHOUT, "
             "within market type):"]
    for e in layers:
        mark = _LAYER_MARK.get(e.get("verdict"), "•")
        verdict = e.get("verdict") or "no comparison yet"
        delta = (f"Δ{_signed_pct(e['delta'])}" if e.get("delta") is not None
                 else "Δ n/a")
        lines.append(
            f"{mark} {e.get('layer')}: {_pct(e.get('present_hit'))} with "
            f"(n={e.get('present_n')}) vs {_pct(e.get('absent_hit'))} without "
            f"(n={e.get('absent_n')}) — {delta} — {verdict}")
    wish = [e for e in layers
            if e.get("miss_missing_rate") is not None
            and e.get("hit_missing_rate") is not None
            and e["miss_missing_rate"] - e["hit_missing_rate"] >= _WISHLIST_GAP]
    wish.sort(key=lambda e: -(e["miss_missing_rate"] - e["hit_missing_rate"]))
    if wish:
        lines.append("\n**Data wishlist** — misses were missing these far "
                     "more often than hits (the 'what we didn't know'):")
        for e in wish[:3]:
            lines.append(
                f"• {e['layer']}: missing on {_pct(e['miss_missing_rate'])} "
                f"of misses vs {_pct(e['hit_missing_rate'])} of hits")
    return "\n".join(lines)


# ---------------------------------------------------------- the worst misses

def _worst_misses(rows: list[dict], today_ct: str) -> list[str]:
    """One audited paragraph per miss — this week's, worst (farthest off the
    settling line) first, capped."""
    week: list[dict] = []
    for r in rows or []:
        if r.get("call_hit") not in (0, False):
            continue
        if not _within_week(r.get("date_ct"), today_ct):
            continue
        week.append(r)
    week.sort(key=lambda r: -abs(_num(r.get("cleared_by")) or 0.0))
    return [_miss_line(r) for r in week[:_WORST]]


def _miss_line(r: dict) -> str:
    call = r.get("line_label") or f"{r.get('market_type')} {r.get('line')}"
    side = "faded" if str(r.get("side") or "").upper() == "NO" else "called"
    head = (f"**{r.get('player')}** — {side} {call} at "
            f"{_pct(_call_prob(r))} · actual {_fmt(r.get('actual'))}"
            + (f" (off by {_fmt(abs(_num(r.get('cleared_by')) or 0))})"
               if r.get("cleared_by") is not None else ""))
    fired = _fired_factors(r.get("evidence") or {})
    parts = [head]
    if fired:
        parts.append("factors: " + ", ".join(fired))
    if r.get("note"):
        parts.append(str(r["note"]))
    return "\n".join(parts)


def _fired_factors(evidence: dict) -> list[str]:
    from props_core.attribution import FACTOR_SPECS, _fired
    out = []
    for key, _label, kind in FACTOR_SPECS:
        v = _num(evidence.get(key))
        if v is not None and _fired(v, kind):
            out.append(f"{_SHORT.get(key, key)} "
                       + (f"×{v:g}" if kind == "multiplier" else f"{v:+g}"))
    return out


# --------------------------------------------------------------------- utils

def _within_week(date_ct, today_ct: str) -> bool:
    try:
        d = datetime.date.fromisoformat(str(date_ct))
        t = datetime.date.fromisoformat(str(today_ct))
    except (TypeError, ValueError):
        return False
    return 0 <= (t - d).days < _PERIOD_DAYS


def _call_prob(r: dict):
    mp = _num(r.get("model_prob"))
    if mp is None:
        return None
    return mp if str(r.get("side") or "").upper() == "YES" else 1.0 - mp


def _pct(v) -> str:
    v = _num(v)
    return "?" if v is None else f"{v * 100:.0f}%"


def _signed_pct(v) -> str:
    v = _num(v)
    return "?" if v is None else f"{v * 100:+.0f}"


def _fmt(v) -> str:
    v = _num(v)
    return "?" if v is None else f"{v:g}"


def _num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None
