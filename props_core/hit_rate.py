"""Recent hit-rate vs a line — 'cleared this line in 7 of the last 10'.

Single responsibility: the one pure rule for the trust stat every sport's card
shows. Deliberately framed as DISPLAY + a training feature, not a probability
input: streaks are mostly variance, but the honest count builds reader trust
and catches level shifts the season rate hides. The caller supplies the recent
stat values (newest first) it already holds; nothing is fetched here.
"""

from __future__ import annotations


def hit_rate_vs_line(values: list | None, line, *,
                     threshold_mode: str = "over",
                     window: int = 10) -> tuple[int, int] | None:
    """``(times_cleared, games_considered)`` for the OVER side of ``line``
    across the most recent ``window`` real values. None when the inputs can't
    support an honest count (no line, fewer than 3 values)."""
    if line is None:
        return None
    try:
        line_f = float(line)
    except (TypeError, ValueError):
        return None
    vals = [float(v) for v in (values or []) if v is not None][:window]
    if len(vals) < 3:
        return None
    if str(threshold_mode or "over") == "at_least":
        hits = sum(1 for v in vals if v >= line_f)
    else:
        hits = sum(1 for v in vals if v > line_f)
    return hits, len(vals)


def hit_rate_display(rate: tuple | None, side: str = "YES") -> str | None:
    """The human string for a hit-rate pair, side-aware: an over lean reads
    'cleared 7 of last 10'; an under lean reads the misses ('stayed under in
    6 of last 10'). None passes through (the surface omits the stat)."""
    if not rate:
        return None
    hits, n = rate
    if str(side or "").upper() in ("NO", "UNDER"):
        return f"stayed under in {n - hits} of last {n}"
    return f"cleared in {hits} of last {n}"
