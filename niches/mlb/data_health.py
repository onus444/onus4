"""Per-game data-source health for the command center.

Single responsibility: for one game's matchup card, report which data sources
actually came through and which were blocked, so the operator can trust (or
distrust) the angles at a glance. It only INSPECTS already-fetched state — the
resolved board entry and each source's own health signal — it never fetches, and
holds no angle logic. A source it can't observe is reported as ``None`` (unknown),
never falsely green; only a genuinely failed fetch is ``False`` (blocked).
"""

from __future__ import annotations


def game_data_health(entry: dict, context: dict | None) -> dict:
    """``{rows, all_ok, blocked, summary}`` for one game. ``rows`` is one entry per
    source ``{source, ok, detail}`` (ok True/False/None); ``summary`` is the short
    line the card shows; ``all_ok`` is True only when nothing is blocked."""
    ctx = context or {}
    rows = [
        _row("MLB Stats API", _stats_ok(entry),
             "lineups, season rates, splits, umpire — the backbone"),
        _row("Statcast (Savant)", _statcast_ok(ctx),
             "xBA / xSLG / barrel — the expected-stats lift"),
        _row("Park factor", _park_ok(entry), "ballpark run/HR factor"),
        _row("Market lines (Odds API)", _consensus_ok(ctx),
             "consensus prop line anchor"),
    ]
    blocked = [r["source"] for r in rows if r["ok"] is False]
    unknown = [r["source"] for r in rows if r["ok"] is None]
    return {
        "rows": rows,
        "blocked": blocked,
        "all_ok": not blocked,
        "summary": _summary(blocked, unknown),
    }


def _row(source: str, ok, detail: str) -> dict:
    return {"source": source, "ok": ok, "detail": detail}


def _summary(blocked: list[str], unknown: list[str]) -> str:
    if blocked:
        return f"⚠ blocked: {', '.join(blocked)}"
    if unknown:
        return f"✓ core data in · {len(unknown)} source(s) unconfirmed"
    return "✓ all data sources in"


def _stats_ok(entry: dict):
    """The Stats API backbone produced a read for this game when there's an early
    read or angle cards to show."""
    if entry.get("theses") or entry.get("preview"):
        return True
    return None


def _statcast_ok(ctx: dict):
    src = ctx.get("pybaseball_source")
    if src is None or not hasattr(src, "statcast_ok"):
        return None
    return src.statcast_ok()


def _park_ok(entry: dict):
    preview = entry.get("preview") or {}
    return True if preview.get("park_factor") is not None else None


def _consensus_ok(ctx: dict):
    # The consensus source is budget-gated and may legitimately sit out a game, so
    # presence of the wired source is reported as 'in' and absence as unknown —
    # never as blocked.
    return True if ctx.get("mlb_prop_consensus") is not None else None
