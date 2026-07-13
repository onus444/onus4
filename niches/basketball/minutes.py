"""Projected minutes — the ``expected_ip`` of basketball.

Single responsibility: turn a player's recent game-log rows into an honest
minutes projection. Minutes are where everything a prop rides on lives —
rotations, blowouts, injuries — so every count model multiplies its per-minute
rate by THIS number. Pure math over the rows ``espn_data.gamelog_rows``
returns; no I/O.

The projection mirrors MLB's workload philosophy: a recency-weighted average of
the games the player actually PLAYED (a DNP tells you about availability, not
rotation size), clamped to a sane range, abstaining (None) when there's nothing
real to project from.
"""

from __future__ import annotations

# A projection needs at least this many played games behind it.
_MIN_GAMES = 3
# Sane single-game bounds: below ~6 minutes a projection is noise; 38+ is a
# 40-minute game's ceiling for even iron-women.
_MIN_MINUTES, _MAX_MINUTES = 6.0, 38.0
# Recency: each step back in time weighs this much less than the game after it.
_DECAY = 0.85
# How many recent played games the projection reads.
_WINDOW = 10


def project_minutes(gamelog_rows: list | None) -> tuple[float | None, int]:
    """``(projected_minutes, games_used)`` from a player's game-log rows
    (newest first). Recency-weighted mean of the last ``_WINDOW`` games with
    real minutes; ``(None, n)`` when fewer than ``_MIN_GAMES`` qualify — the
    models abstain rather than guess a rotation."""
    minutes = [float(r["min"]) for r in (gamelog_rows or [])
               if r.get("min") is not None and float(r["min"]) > 0.0]
    minutes = minutes[:_WINDOW]
    if len(minutes) < _MIN_GAMES:
        return None, len(minutes)
    weights = [_DECAY ** i for i in range(len(minutes))]   # newest first
    proj = sum(w * m for w, m in zip(weights, minutes)) / sum(weights)
    return round(max(_MIN_MINUTES, min(_MAX_MINUTES, proj)), 2), len(minutes)


def per_minute_rate(gamelog_rows: list | None, stat: str) -> float | None:
    """The player's season per-minute rate for ``stat`` over their played
    games — total stat / total minutes, the stable denominator that survives a
    short night. None when the log can't support it (models abstain)."""
    tot_stat = tot_min = 0.0
    games = 0
    for r in gamelog_rows or []:
        m, v = r.get("min"), r.get(stat)
        if m is None or v is None or float(m) <= 0.0:
            continue
        games += 1
        tot_min += float(m)
        tot_stat += float(v)
    # Both floors: enough GAMES (one big night isn't a rate) and enough
    # MINUTES (three 2-minute cameos aren't either).
    if games < _MIN_GAMES or tot_min < _MIN_GAMES * _MIN_MINUTES:
        return None
    return tot_stat / tot_min


def stat_stddev(gamelog_rows: list | None, stat: str,
                min_games: int = 5) -> float | None:
    """The player's own game-to-game standard deviation for ``stat`` — the
    honest tail width the points/PRA models price with (a star's 18±7 and a
    role player's 8±3 are different bets at the same line). None below
    ``min_games`` played games."""
    vals = [float(r[stat]) for r in (gamelog_rows or [])
            if r.get(stat) is not None and r.get("min") is not None
            and float(r["min"]) > 0.0]
    if len(vals) < min_games:
        return None
    mean = sum(vals) / len(vals)
    var = sum((v - mean) ** 2 for v in vals) / max(1, len(vals) - 1)
    return round(var ** 0.5, 3)
