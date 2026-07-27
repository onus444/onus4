"""Multi-season priors — what a player has actually done, weighted by recency.

Single responsibility: fold a player's past-season rows into the per-90 raw
material the models price from. Pure — rows in, weighted totals out.

Why several seasons rather than one. FPL's bootstrap totals RESET when a new
season starts, so on matchday 1 a model reading them knows nothing about
anybody. The per-player history endpoint keeps every completed season, so the
cold start can open on real numbers instead of positional constants.

Why WEIGHTED rather than pooled. A rate estimate assumes it is measuring one
stable thing, and a player is not stable across four years — he ages, changes
clubs, changes roles, comes back from injury. Averaging four seasons flat says
"this is what he does" when it really says "this is what four different
versions of him did". So each season is discounted by how long ago it was:
last season dominates, the one before contributes, a four-year-old season
whispers. Nothing is thrown away and nothing old is trusted like it's new.

The quiet win is coverage. A young player with 600 minutes last season gets
shrunk almost entirely to his positional baseline — which, under the abstain
rule, means he doesn't publish at all. Three seasons give him a real sample,
so MORE players become honestly priceable, not fewer.

Both the totals and the minutes are weighted, so the resulting rate is a
recency-weighted, minutes-weighted average — and the weighted minutes are also
the honest SAMPLE SIZE for shrinkage, which keeps an old thin season from
buying unearned confidence.
"""

from __future__ import annotations

# How much each season back is discounted. 0.55 makes last season worth about
# twice the one before it, and a four-year-old season worth roughly a sixth —
# present, but never competing with recent evidence.
SEASON_DECAY = 0.55
# Seasons older than this are dropped entirely; by then it is a different
# player in a different body.
MAX_SEASONS = 5

# Our per-90 vocabulary → the FPL history field it comes from. 'goal' prefers
# expected goals (chance quality, less finishing luck) and falls back to actual
# goals for seasons predating FPL's xG publication — see _goal_total.
XG_STATS = {"goal": ("xg", "goals"), "assists": ("xa", "assists")}
PLAIN_STATS = {"saves": "saves"}
STATS = tuple(XG_STATS) + tuple(PLAIN_STATS)


def season_rows(records) -> list[dict]:
    """The completed-season rows from a normalized element-summary payload,
    newest first. ``record_type == 'player_season'`` is what the FPL source
    tags them with; anything else (per-gameweek rows) is ignored here."""
    rows = [r for r in records or []
            if isinstance(r, dict) and r.get("record_type") == "player_season"
            and (r.get("minutes") or 0) > 0]
    # FPL lists past seasons oldest-first; we want newest-first for decay.
    return sorted(rows, key=lambda r: str(r.get("season") or ""),
                  reverse=True)[:MAX_SEASONS]


def weighted_priors(rows) -> dict:
    """``{"totals": {stat: total}, "minutes": {stat: minutes}, "seasons": n}``.

    Minutes are per-stat on purpose: expected goals were not published for
    every season, so a player may have four seasons of saves behind him and
    only two of xG. Pairing each stat's total with the minutes of the seasons
    that actually reported it is what keeps the rate honest — a numerator and
    a denominator covering the same games."""
    seasons = season_rows(rows)
    totals = {stat: 0.0 for stat in STATS}
    minutes = {stat: 0.0 for stat in STATS}
    for i, row in enumerate(seasons):
        weight = SEASON_DECAY ** i
        mins = _num(row.get("minutes")) or 0.0
        if mins <= 0:
            continue
        for stat in STATS:
            value = _stat_total(row, stat)
            if value is None:
                continue          # not published that season — not a zero
            totals[stat] += weight * value
            minutes[stat] += weight * mins
    return {
        "totals": {k: round(v, 4) for k, v in totals.items() if minutes[k] > 0},
        "minutes": {k: round(v, 2) for k, v in minutes.items() if v > 0},
        "seasons": len(seasons),
    }


def seasons_covered(entry: dict | None) -> int:
    return int((entry or {}).get("seasons") or 0)


# --------------------------------------------------------------------- internals

def _stat_total(row: dict, stat: str):
    """One season's total for one stat, or None when that season didn't
    publish it. None is not zero — a season with no xG column must not read
    as a season in which the player generated no chances."""
    if stat in PLAIN_STATS:
        return _num(row.get(PLAIN_STATS[stat]))
    expected_key, actual_key = XG_STATS[stat]
    expected, actual = _num(row.get(expected_key)), _num(row.get(actual_key))
    if _published(expected, actual):
        return expected
    # Pre-xG seasons: fall back to what he ACTUALLY did. Noisier (finishing
    # luck is in it) but still a real measurement of this player — a degrade,
    # never an invention.
    return actual


def _published(expected, actual) -> bool:
    """Whether an expected-goals style figure was really published.

    FPL only began carrying xG/xA partway through its history, and an absent
    stat can arrive as 0.0 rather than null. A player cannot score while
    generating exactly zero expected goals, so ``expected == 0`` alongside a
    non-zero ``actual`` is a contradiction that identifies the gap precisely —
    no guessing at which season the column appeared."""
    if expected is None:
        return False
    if expected == 0.0 and (actual or 0) > 0:
        return False
    return True


def _num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None
