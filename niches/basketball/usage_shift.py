"""Usage shift — what a ruled-out teammate's production does to a prop.

Single responsibility: turn "these teammates are OUT tonight" into a bounded
per-stat multiplier for the players who remain. With 11-player basketball
rosters this is the single biggest public, exploitable prop edge: when a
20%-of-team-scoring starter sits, the remaining rotation absorbs most of those
possessions, and the books are sometimes slow to reprice role players.

Pure math: the caller supplies the out players' per-game production and the
team's per-game total for the stat (both from game logs / team env it already
holds); this converts the vacated SHARE into a shrunk, clamped lift. No I/O.
"""

from __future__ import annotations

# How much of a vacated share the remaining rotation absorbs as extra
# production (the rest disappears into a slower, thinner offense).
_ABSORPTION = 0.55
# The lift is a nudge with teeth, never a takeover: at most +20%.
_FACTOR_HI = 1.20


def usage_factor(out_players_stat_pg: float | None,
                 team_stat_pg: float | None) -> float:
    """The multiplier a stat prop earns from teammates ruled OUT: 1.0 when
    nothing is vacated (or the inputs are too thin to trust), rising with the
    vacated share of the team's per-game total, shrunk by the absorption rate
    and clamped. Never below 1.0 — an out teammate never *hurts* the remaining
    players' counting stats in this v1 read."""
    try:
        out_pg = float(out_players_stat_pg or 0.0)
        team_pg = float(team_stat_pg) if team_stat_pg else 0.0
    except (TypeError, ValueError):
        return 1.0
    if out_pg <= 0.0 or team_pg <= 0.0:
        return 1.0
    share = min(0.5, out_pg / team_pg)          # a >50% read is a data error
    return round(min(_FACTOR_HI, 1.0 + _ABSORPTION * share), 4)


def vacated_stat_pg(out_player_logs: list[list] | None, stat: str) -> float:
    """The summed per-game production of the OUT players for one stat, from
    each player's game-log rows (the shape ``espn_data.gamelog_rows`` returns).
    Players with no readable log contribute nothing — honest under-counting
    beats an invented share."""
    total = 0.0
    for rows in out_player_logs or []:
        vals = [float(r[stat]) for r in (rows or [])
                if r.get(stat) is not None and r.get("min") is not None
                and float(r["min"]) > 0.0]
        if vals:
            total += sum(vals) / len(vals)
    return round(total, 3)
