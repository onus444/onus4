"""Per-stat opponent environment — each stat gets ITS OWN defense read.

Single responsibility: turn per-team ALLOWED-per-game tables (what opponents
collect against each team, stat by stat) into a bounded matchup factor for one
stat — replacing the v1 points-only environment that multiplied every stat by
the opponent's points allowed. That v1 shortcut is the receipts' proven bias:
points-allowed is directionally WRONG for rebounds (high-scoring opponents make
more shots; made shots produce fewer rebounds) and irrelevant for threes (the
driver is threes allowed, not points). Here rebounds are priced off rebounds
allowed, assists off assists allowed, threes off threes allowed, points off
points allowed — each vs its own league average, shrunk and clamped exactly as
conservatively as before.

A positional refinement (defense-vs-position: what a team allows to guards vs
forwards vs centers) multiplies on top at a smaller weight when available.

Keys are NORMALIZED TEAM NAMES (the one identity ESPN slates, stats.wnba.com,
and RotoWire all share — no id crosswalk to drift). Pure math over tables the
adapter (``league_stats``) assembles; no I/O. Every missing read degrades to a
neutral 1.0 — an unknown opponent never fakes a signal.
"""

from __future__ import annotations

# Mirrors v1 pace_defense bounds: the env is a nudge, never a takeover.
_MIN_GAMES = 3
_WEIGHT = 0.6
_FACTOR_LO, _FACTOR_HI = 0.88, 1.12
# The positional refinement is a smaller nudge on top.
_POS_WEIGHT = 0.4
_POS_LO, _POS_HI = 0.94, 1.06
# The combined product stays inside honest bounds.
_COMBINED_LO, _COMBINED_HI = 0.85, 1.15

# The stats the environment knows (thesis stat vocabulary → allowed-table key).
_ALLOWED_KEY = {"points": "pts", "rebounds": "reb", "assists": "ast",
                "threes": "fg3m"}
# PRA blends its components' factors at a typical stat mix.
_PRA_MIX = (("points", 0.6), ("rebounds", 0.25), ("assists", 0.15))


def build_stat_env(*, allowed: dict | None = None,
                   games_played: dict | None = None,
                   dvp: dict | None = None) -> dict:
    """The environment bundle ``stat_opponent_factor`` reads.

    ``allowed`` — {normalized_team_name: {"pts","reb","ast","fg3m"}} per-game
    allowed (any stat may be missing). ``games_played`` — {name: gp} backing
    the sample floor. ``dvp`` — {normalized_team_name: {"G"/"F"/"C":
    {"pts","reb","ast","fg3m"}}} defense-vs-position allowed."""
    allowed = {norm_team(k): dict(v) for k, v in (allowed or {}).items()}
    gp = {norm_team(k): int(v) for k, v in (games_played or {}).items()}
    dvp_t = {norm_team(k): {str(p).upper()[:1]: dict(s)
                            for p, s in (pos or {}).items()}
             for k, pos in (dvp or {}).items()}
    league = _league_averages(allowed, gp)
    dvp_league = _dvp_league_averages(dvp_t)
    return {"allowed": allowed, "gp": gp, "league": league,
            "dvp": dvp_t, "dvp_league": dvp_league}


def stat_opponent_factor(env: dict | None, opponent_name, stat: str,
                         position: str | None = None) -> float:
    """The bounded matchup multiplier for ``stat`` against ``opponent_name``:
    the opponent's allowed-per-game for THIS stat vs league average (shrunk,
    clamped), refined by what they allow to the player's position when that
    read exists. 1.0 whenever any leg of the read is too thin."""
    if not env:
        return 1.0
    if stat == "pra":
        f = 1.0
        for component, w in _PRA_MIX:
            f *= stat_opponent_factor(env, opponent_name, component,
                                      position) ** w
        return round(max(_COMBINED_LO, min(_COMBINED_HI, f)), 4)
    key = _ALLOWED_KEY.get(stat)
    if key is None:
        return 1.0
    base = _allowed_factor(env, norm_team(opponent_name), key)
    pos = _positional_factor(env, norm_team(opponent_name), key, position)
    return round(max(_COMBINED_LO, min(_COMBINED_HI, base * pos)), 4)


# ------------------------------------------------------------------ internals
def _allowed_factor(env: dict, opp: str, key: str) -> float:
    league = (env.get("league") or {}).get(key)
    rec = (env.get("allowed") or {}).get(opp) or {}
    val = rec.get(key)
    if not league or val is None:
        return 1.0
    if int((env.get("gp") or {}).get(opp) or 0) < _MIN_GAMES:
        return 1.0
    shrunk = 1.0 + _WEIGHT * (float(val) / float(league) - 1.0)
    return max(_FACTOR_LO, min(_FACTOR_HI, shrunk))


def _positional_factor(env: dict, opp: str, key: str,
                       position: str | None) -> float:
    pos = str(position or "").upper()[:1]
    if pos not in ("G", "F", "C"):
        return 1.0
    league = ((env.get("dvp_league") or {}).get(pos) or {}).get(key)
    val = (((env.get("dvp") or {}).get(opp) or {}).get(pos) or {}).get(key)
    if not league or val is None:
        return 1.0
    shrunk = 1.0 + _POS_WEIGHT * (float(val) / float(league) - 1.0)
    return max(_POS_LO, min(_POS_HI, shrunk))


def _league_averages(allowed: dict, gp: dict) -> dict:
    out: dict = {}
    for key in ("pts", "reb", "ast", "fg3m"):
        vals = [float(rec[key]) for name, rec in allowed.items()
                if rec.get(key) is not None
                and int(gp.get(name) or 0) >= _MIN_GAMES]
        if vals:
            out[key] = sum(vals) / len(vals)
    return out


def _dvp_league_averages(dvp: dict) -> dict:
    acc: dict = {}
    for pos_map in dvp.values():
        for pos, stats in pos_map.items():
            slot = acc.setdefault(pos, {})
            for key, val in stats.items():
                if val is None:
                    continue
                slot.setdefault(key, []).append(float(val))
    return {pos: {k: sum(v) / len(v) for k, v in stats.items() if v}
            for pos, stats in acc.items()}


def norm_team(name) -> str:
    """The shared team identity: lowercase, squeezed whitespace — 'Chicago
    Sky' from ESPN, stats.wnba.com, and RotoWire all land on one key."""
    return " ".join(str(name or "").lower().split())
