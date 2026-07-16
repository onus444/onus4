"""Game script — what the betting market says tonight's game LOOKS like.

Single responsibility: turn the game-level consensus the engine already fetches
(the featured Odds API board: de-vigged moneyline + total — zero new credits)
into two bounded prop adjustments the v1 model was blind to:

  * blowout risk → a MINUTES haircut. Starters in 20+ point games play ~28–32
    minutes instead of 34–38; a big favorite/underdog gap means both rotations
    shorten late. The projection multiplied minutes as if every game stays
    close — the biggest single source of the points-model's ±5.4 noise.
  * the game total → a TODAY-specific pace nudge. The per-stat environment
    already embeds each opponent's season pace; the total captures how THIS
    matchup deviates, so it is shrunk hard and clamped small (no double count).

Pure math over the board record; the caller matches the game by team names.
Missing consensus → every factor 1.0 (the market's absence is not a signal).
"""

from __future__ import annotations

from niches.basketball.stat_env import norm_team

# Win probability → expected margin: ~3.3% of win probability per point around
# a coin flip (the standard basketball spread↔moneyline conversion), capped.
_PROB_PER_POINT = 0.033
_MARGIN_CAP = 20.0
# Minutes haircut: nothing inside a 6-point expected margin, then ~0.8% of
# minutes per extra expected point, capped at 10% (the blowout ceiling).
_HAIRCUT_FREE_MARGIN = 6.0
_HAIRCUT_PER_POINT = 0.008
_HAIRCUT_CAP = 0.10
# Starters (heavy projected minutes) eat the haircut fully; deep bench barely.
_FULL_HAIRCUT_MINUTES = 34.0
# Total → pace nudge: heavily shrunk, tightly clamped (season pace is already
# inside the per-stat environment; this is only the matchup deviation).
_PACE_WEIGHT = 0.35
_PACE_LO, _PACE_HI = 0.94, 1.06


def match_game(board_games: list | None, home_name, away_name) -> dict | None:
    """The consensus record for one slate game, matched by normalized team
    names against the Odds API board (both speak full display names). None when
    the game isn't quoted."""
    h, a = norm_team(home_name), norm_team(away_name)
    if not h or not a:
        return None
    for g in board_games or []:
        gh = norm_team(getattr(g, "home_team", None))
        ga = norm_team(getattr(g, "away_team", None))
        if gh == h and ga == a:
            return {"prob_home": getattr(g, "prob_home", None),
                    "prob_away": getattr(g, "prob_away", None),
                    "total_point": getattr(g, "total_point", None)}
    return None


def expected_margin(win_prob) -> float | None:
    """The expected scoring margin implied by a de-vigged win probability
    (positive = this team expected to win by that many). None when unpriced."""
    try:
        p = float(win_prob)
    except (TypeError, ValueError):
        return None
    if not 0.0 < p < 1.0:
        return None
    margin = (p - 0.5) / _PROB_PER_POINT
    return round(max(-_MARGIN_CAP, min(_MARGIN_CAP, margin)), 2)


def blowout_minutes_factor(margin, projected_minutes) -> float:
    """The minutes multiplier blowout risk earns: 1.0 inside a competitive
    expected margin, shrinking toward -10% as the expected gap grows — scaled
    by the player's minutes load, because the haircut lands on the starters
    who'd otherwise be projected for a full closing shift."""
    try:
        m = abs(float(margin))
        mins = float(projected_minutes or 0.0)
    except (TypeError, ValueError):
        return 1.0
    haircut = min(_HAIRCUT_CAP,
                  max(0.0, (m - _HAIRCUT_FREE_MARGIN) * _HAIRCUT_PER_POINT))
    if haircut <= 0.0:
        return 1.0
    load = min(1.0, mins / _FULL_HAIRCUT_MINUTES)
    return round(1.0 - haircut * load, 4)


def total_pace_factor(total_point, league_avg_total) -> float:
    """The bounded production nudge tonight's TOTAL earns vs the league's
    average total — the matchup-specific pace read. 1.0 when either side of
    the comparison is missing."""
    try:
        t = float(total_point)
        avg = float(league_avg_total)
    except (TypeError, ValueError):
        return 1.0
    if t <= 0.0 or avg <= 0.0:
        return 1.0
    shrunk = 1.0 + _PACE_WEIGHT * (t / avg - 1.0)
    return round(max(_PACE_LO, min(_PACE_HI, shrunk)), 4)


def league_average_total(board_games: list | None) -> float | None:
    """The average posted total across the board — the day's own baseline, so
    no hardcoded league constant goes stale."""
    totals = []
    for g in board_games or []:
        t = getattr(g, "total_point", None)
        try:
            if t is not None and float(t) > 0:
                totals.append(float(t))
        except (TypeError, ValueError):
            continue
    return sum(totals) / len(totals) if totals else None
