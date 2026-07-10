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


def thesis_won(side: str, line, threshold_mode: str,
               actual: float | None) -> bool | None:
    """Whether the thesis's lean was right. The YES 'event' is the over /
    at-least happening; a BACK (side=YES) thesis wins when it does, a FADE
    (side=NO) wins when it doesn't. None when the actual or line is missing."""
    if actual is None or line is None:
        return None
    try:
        line = float(line)
    except (TypeError, ValueError):
        return None
    if (threshold_mode or "over") == "at_least":
        event = actual >= line
    else:
        event = actual > line
    return event if str(side).upper() == "YES" else (not event)


def event_occurred(row: dict) -> int | None:
    """For an ALREADY-settled ledger row, recover whether the prop EVENT happened
    (the over / at-least came in) from the stored win/loss and side — the inverse
    of ``thesis_won``. A YES lean's win means the event happened; a NO lean's win
    means it didn't. ``1`` / ``0`` / ``None`` (unsettled). The single rule the
    calibration and baseline learners both read, so 'did it happen' is defined
    once."""
    outcome = row.get("outcome")
    if outcome is None:
        return None
    return int(outcome) if str(row.get("side")).upper() == "YES" \
        else 1 - int(outcome)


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
