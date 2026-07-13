"""Team scoring environment — pace + defense as one honest multiplier.

Single responsibility: from a window of FINAL games (the slate records the
scoreboard already returns, with scores), compute each team's points-for /
points-against per game and turn an opponent into a bounded environment factor
for a counting prop. Points-based on purpose for v1: a full possession-count
pace model needs box-total sweeps ESPN charges nothing for but the scan clock
does; the calibration layer corrects residual bias exactly as it did for MLB,
and a possession upgrade slots in behind the same function signature.

Pure math over game records; no I/O (the niche feeds it slates it already has).
"""

from __future__ import annotations

# A team's environment read needs at least this many finals behind it.
_MIN_GAMES = 3
# The factor is a nudge, never a takeover: ±12% bounds.
_FACTOR_LO, _FACTOR_HI = 0.88, 1.12
# How much of the raw environment deviation is applied (shrinkage toward 1.0).
_WEIGHT = 0.6


def team_env(final_games: list | None) -> dict:
    """``{team_id: {gp, pts_for_pg, pts_against_pg}}`` over a window of final
    games (the scoreboard record shape: home/away team ids + scores). Games
    missing a score or an id are skipped."""
    acc: dict = {}
    for g in final_games or []:
        h, a = _int(g.get("home_team_id")), _int(g.get("away_team_id"))
        hs, as_ = _num(g.get("home_score")), _num(g.get("away_score"))
        if None in (h, a, hs, as_):
            continue
        for tid, pf, pa in ((h, hs, as_), (a, as_, hs)):
            rec = acc.setdefault(tid, {"gp": 0, "pf": 0.0, "pa": 0.0})
            rec["gp"] += 1
            rec["pf"] += pf
            rec["pa"] += pa
    return {tid: {"gp": r["gp"],
                  "pts_for_pg": round(r["pf"] / r["gp"], 2),
                  "pts_against_pg": round(r["pa"] / r["gp"], 2)}
            for tid, r in acc.items() if r["gp"] > 0}


def league_average_points(env: dict) -> float | None:
    """The league's average points scored per team-game over the window."""
    rows = [r for r in env.values() if r["gp"] >= 1]
    if not rows:
        return None
    return sum(r["pts_for_pg"] for r in rows) / len(rows)


def opponent_factor(env: dict, opponent_team_id) -> float:
    """The bounded environment multiplier a matchup puts on a counting stat:
    an opponent that concedes more points than league average lifts it, a
    clamp-down defense cuts it. 1.0 (neutral) whenever the read is too thin —
    an unknown opponent never fakes a signal."""
    league = league_average_points(env)
    rec = env.get(_int(opponent_team_id))
    if not league or not rec or rec["gp"] < _MIN_GAMES:
        return 1.0
    raw = rec["pts_against_pg"] / league
    shrunk = 1.0 + _WEIGHT * (raw - 1.0)
    return round(max(_FACTOR_LO, min(_FACTOR_HI, shrunk)), 4)


def _num(v):
    try:
        return float(v) if v is not None and str(v) != "" else None
    except (TypeError, ValueError):
        return None


def _int(v):
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None
