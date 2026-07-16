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


# ------------------------------------------------------------- v2 additions
# A star RETURNING deflates teammates by the mirror of the absorption rule —
# the share they reclaim comes back out of the rotation that absorbed it.
_RETURN_FLOOR = 0.85
# The usage weighting: a high-usage remaining player absorbs more of a vacated
# share than a low-usage one; the multiplier on (lift - 1) stays bounded.
_USG_WEIGHT_LO, _USG_WEIGHT_HI = 0.6, 1.5
# Returning detection: the player must have missed at least this many of the
# team's most recent games (and played before that) to count as returning.
_MIN_MISSED = 2
_MIN_PLAYED_ROWS = 5


def returning_factor(returning_stat_pg: float | None,
                     team_stat_pg: float | None) -> float:
    """The multiplier a stat prop takes when a teammate RETURNS after missing
    games: the mirror of ``usage_factor`` — the reclaimed share deflates the
    remaining rotation, bounded and floored. 1.0 when nothing is reclaimed
    (or the read is too thin). This is the previously-unmodeled direction the
    v1 usage floor (never below 1.0) explicitly punted on."""
    try:
        back_pg = float(returning_stat_pg or 0.0)
        team_pg = float(team_stat_pg) if team_stat_pg else 0.0
    except (TypeError, ValueError):
        return 1.0
    if back_pg <= 0.0 or team_pg <= 0.0:
        return 1.0
    share = min(0.5, back_pg / team_pg)
    return round(max(_RETURN_FLOOR, 1.0 - _ABSORPTION * share), 4)


def absorption_weight(player_usg: float | None,
                      teammates_avg_usg: float | None) -> float:
    """How much of a team-level usage lift THIS player absorbs, from official
    usage rates: a 28%-usage guard soaks up more of a vacated share than a
    12%-usage specialist. Bounded; 1.0 (uniform, the v1 behavior) whenever
    usage rates aren't available."""
    try:
        usg = float(player_usg) if player_usg else 0.0
        avg = float(teammates_avg_usg) if teammates_avg_usg else 0.0
    except (TypeError, ValueError):
        return 1.0
    if usg <= 0.0 or avg <= 0.0:
        return 1.0
    return round(max(_USG_WEIGHT_LO, min(_USG_WEIGHT_HI, usg / avg)), 4)


def scaled_shift(base_factor: float, weight: float) -> float:
    """A usage-style factor with the player's absorption weight applied to its
    DEVIATION (1.18 lift at weight 1.5 → 1.27; at 0.6 → 1.108), preserving the
    neutral point and the direction."""
    return round(1.0 + (float(base_factor) - 1.0) * float(weight), 4)


def is_returning(player_rows: list | None, team_recent_game_ids: list | None,
                 min_missed: int = _MIN_MISSED) -> bool:
    """Whether a player (active today — the caller already excluded OUT and
    questionable) is RETURNING: they played real minutes earlier this season
    but appear in NONE of the team's last ``min_missed`` games, while having
    played in at least one earlier recent game. Conservative on thin data —
    an unknown never fakes a return."""
    rows = [r for r in (player_rows or [])
            if r.get("min") is not None and float(r["min"]) > 0.0]
    if len(rows) < _MIN_PLAYED_ROWS:
        return False
    team_ids = [str(g) for g in (team_recent_game_ids or []) if g]
    if len(team_ids) <= min_missed:
        return False
    played_ids = {str(r.get("event_id")) for r in rows if r.get("event_id")}
    recent, earlier = team_ids[:min_missed], team_ids[min_missed:]
    if any(g in played_ids for g in recent):
        return False                        # they played recently — not a return
    return any(g in played_ids for g in earlier)
