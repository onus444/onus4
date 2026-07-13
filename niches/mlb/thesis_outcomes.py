"""Did a delivered thesis turn out right? — pure outcome evaluation.

Single responsibility: given a recorded thesis (its prop type, standard line,
threshold mode, and BACK/FADE side) and the subject's ACTUAL stat line from the
final box score, decide whether the thesis won. It maps each prop type to the
stat that settles it (a strikeout thesis reads the PITCHING line; HR/hits/total-
base theses read the BATTING line, so a batter's own strikeouts never settle a
pitcher prop), then applies the over/at-least semantics.

Holds no SQL (the repo's job), no box-score fetching (the data source's job), and
no thesis generation. Pure functions over plain dicts; never raises.
"""

from __future__ import annotations

# The generic outcome semantics live in the sport-agnostic core; re-exported
# here so every existing import path keeps working.
from props_core.outcomes import event_occurred, thesis_won  # noqa: F401

# Batting prop type -> the box-score batting keys that sum to the settled stat.
_BATTING_KEYS = {
    "player_home_run": ("homeRuns",),
    "player_hits": ("hits",),
    "player_total_bases": ("totalBases",),
    "player_stolen_bases": ("stolenBases",),
    "player_hits_runs_rbis": ("hits", "runs", "rbi"),
    "player_walks": ("baseOnBalls",),
}


def actual_value(market_type: str, stats: dict) -> float | None:
    """The actual stat that settles ``market_type`` from a ``{"batting": {...},
    "pitching": {...}}`` box-score dict, or None when absent. A strikeout thesis
    reads pitching strikeouts (or outs); batter theses read the batting line."""
    if not isinstance(stats, dict):
        return None
    if market_type == "player_strikeouts":
        v = (stats.get("pitching") or {}).get("strikeOuts")
        return _num(v)
    if market_type == "player_pitcher_outs":
        # Outs recorded = 3 x innings pitched; the box-score line carries it
        # directly (falling back to innings-pitched thirds upstream).
        v = (stats.get("pitching") or {}).get("outs")
        return _num(v)
    keys = _BATTING_KEYS.get(market_type)
    if not keys:
        return None
    batting = stats.get("batting") or {}
    total, seen = 0.0, False
    for k in keys:
        v = _num(batting.get(k))
        if v is not None:
            total += v
            seen = True
    return total if seen else None


def settle_thesis(thesis_row: dict, stats: dict) -> tuple[bool | None, float | None]:
    """``(won, actual_value)`` for a recorded thesis against a box-score line.
    ``won`` is None when the stat can't be resolved (the caller leaves it pending
    rather than guessing)."""
    actual = actual_value(thesis_row.get("market_type"), stats)
    won = thesis_won(thesis_row.get("side"), thesis_row.get("line"),
                     thesis_row.get("threshold_mode"), actual)
    return won, actual


def _num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None
