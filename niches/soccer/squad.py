"""Squad assembly — who is available for each match, with their rates.

Single responsibility: join the FPL player universe (rates, availability,
history) to this slate's matches, producing the per-match player list the
thesis prices. This is the sport's identity + availability spine:

* FPL is the anchor (its own player/team ids, official availability with the
  club's stated chance of playing, and the per-90 raw material).
* The fixture calendar supplies the congestion flag — the rotation-risk input
  that separates a 90-minute starter from a rested one.
* ESPN's slate supplies the match ids everything else is keyed by.

One pass per scan, so a 10-match matchday costs one FPL read. Every part is
best-effort: a cold source yields fewer players, never a crash and never a
fabricated squad.
"""

from __future__ import annotations

import logging

from niches.soccer.identity import espn_id_for, is_resolved
from niches.soccer.minutes import is_congested
from niches.soccer.roles import has_role_data, role_facts

log = logging.getLogger(__name__)

# The FPL stat keys → our per-90 stat vocabulary. xG/xA are the honest inputs
# for goals/assists (they measure chance quality, not finishing luck).
_TOTALS = {"goal": "xg", "assists": "xa", "saves": "saves"}


def build_squads(fpl_source, data, matches: list, now: float,
                 registry: dict | None = None,
                 history: dict | None = None,
                 shots: dict | None = None) -> dict:
    """``{players_by_game, fixture_calendar}`` for one scan.

    ``players_by_game`` maps ESPN match id → the player dicts the thesis
    reads. Empty when FPL is cold — the niche then publishes nothing for the
    slate, which is the honest outcome (no squad data, no props).

    ``registry`` is the resolved identity registry. It is a HARD GATE: a
    player we cannot tie to a specific real person is not priced at all
    (CLAUDE.md RULE 1). Passing None disables the gate and is only for callers
    that have no ESPN side to resolve against."""
    if fpl_source is None or not matches:
        return {"players_by_game": {}, "fixture_calendar": {}}
    rows = _fpl(fpl_source, {"kind": "bootstrap"})
    players = [r for r in rows if r.get("record_type") == "player"]
    teams = {r.get("team_id"): r for r in rows
             if r.get("record_type") == "team"}
    if not players:
        return {"players_by_game": {}, "fixture_calendar": {}}

    fixtures = _fpl(fpl_source, {"kind": "fixtures"})
    calendar = _calendar(fixtures)
    # Did this payload actually carry the published set-piece orders? The
    # data audit grades the layer honestly rather than assuming it's there.
    roles_available = has_role_data(players)
    by_team: dict = {}
    for p in players:
        by_team.setdefault(p.get("team_id"), []).append(p)

    out: dict = {}
    for m in matches:
        home_id = _team_id_for(m.get("home_team"), teams)
        away_id = _team_id_for(m.get("away_team"), teams)
        squad = []
        for team_id, is_home, opponent in ((home_id, True,
                                            m.get("away_team")),
                                           (away_id, False,
                                            m.get("home_team"))):
            if team_id is None:
                continue
            congested = is_congested(m.get("game_datetime"),
                                     calendar.get(team_id, []))
            for p in by_team.get(team_id, []):
                entry = _player_entry(p, is_home, opponent, congested,
                                      roles_available, registry, history,
                                      shots)
                if entry is not None:
                    squad.append(entry)
        if squad:
            out[str(m.get("game_id"))] = squad
    return {"players_by_game": out, "fixture_calendar": calendar}


def _player_entry(p: dict, is_home: bool, opponent, congested: bool,
                  roles_available: bool = False, registry: dict | None = None,
                  history: dict | None = None, shots: dict | None = None):
    """One player's thesis input, or None when he can't be priced at all."""
    if str(p.get("availability") or "active") == "out":
        return None                     # ruled out — no prop, full stop
    if registry is not None and not is_resolved(registry, p.get("player_id")):
        # We could not say WHICH REAL PERSON this row is. Publishing a
        # confident number under a name we haven't confirmed is exactly the
        # failure RULE 1 forbids, so he gets no prop rather than a guess.
        return None
    minutes = float(p.get("minutes") or 0)
    apps = _appearances(minutes)
    # Priors: several completed seasons, recency-weighted, when the history
    # store has warmed for this player. Otherwise FPL's bootstrap totals —
    # which are CURRENT-season once a season is under way and reset to zero at
    # the rollover, which is exactly the blindness the store exists to fix.
    prior = _priors(p, history)
    # The shot tally is keyed by the CONFIRMED ESPN athlete id, and its
    # minutes cover only the matches it actually observed him play — see
    # shot_history's denominator rule.
    from niches.soccer.shot_history import shot_rates
    current_totals, current_minutes = shot_rates(
        shots, espn_id_for(registry, p.get("player_id")),
        (minutes / apps) if apps else None)
    # Shots aren't in FPL's payload; xG is the closest honest proxy for shot
    # VOLUME only in aggregate, so shots/SOT rely on the positional baseline
    # until per-match history accumulates. Stated, not hidden.
    roles = role_facts(p)
    return {
        "player": p.get("player"), "player_id": p.get("player_id"),
        # The CONFIRMED ESPN athlete id for this same person. FPL ids and ESPN
        # ids are different number spaces, so settlement must join on this and
        # never on player_id (see niches/soccer/identity.py).
        "espn_player_id": espn_id_for(registry, p.get("player_id")),
        # Set-piece duty, read from FPL's published orders (never guessed).
        **roles,
        "fpl_record": {"id": p.get("player_id")},
        "team": p.get("team_id"), "position": p.get("position"),
        "is_home": is_home, "opponent": opponent,
        "availability": p.get("availability"),
        "chance_next": p.get("chance_next"),
        "avg_minutes": (minutes / apps) if apps else None,
        "start_rate": _start_rate(p, apps),
        "appearances": apps,
        "prior_totals": prior["totals"],
        "prior_minutes": prior["minutes"],
        "prior_minutes_by_stat": prior["minutes_by_stat"],
        "prior_seasons": prior["seasons"],
        # THIS season's observed shots — the only current-season sample soccer
        # has, and the one thing that makes the shot props publishable.
        "current_totals": current_totals, "current_minutes": current_minutes,
        "congested": congested,
        "has_role_data": roles_available,
        "recent_values": {},
        "save_rate": _save_rate(p),
        # How many shots on target he'll face is a fact about the OPPONENT,
        # not about him — the thesis reads it from the team-env table.
        "opp_sot_per90": None,
    }


def _priors(p: dict, history: dict | None) -> dict:
    """This player's prior raw material: several recency-weighted seasons from
    the history store when it has warmed for him, else FPL's bootstrap totals.

    The bootstrap path is the one that goes blind at the season rollover — its
    totals reset to zero — so a warm store is strictly better and a cold one
    is exactly today's behaviour."""
    from niches.soccer.player_history_store import priors_for
    entry = priors_for(history, p.get("player_id"))
    if entry and entry.get("minutes"):
        by_stat = dict(entry.get("minutes") or {})
        return {"totals": dict(entry.get("totals") or {}),
                # The overall figure is the deepest stat's sample — only a
                # fallback for a stat the store has no minutes for.
                "minutes": max(by_stat.values()),
                "minutes_by_stat": by_stat,
                "seasons": int(entry.get("seasons") or 0)}
    minutes = float(p.get("minutes") or 0)
    return {"totals": {stat: p.get(key) for stat, key in _TOTALS.items()},
            "minutes": minutes or None, "minutes_by_stat": {}, "seasons": 0}


def _save_rate(p: dict):
    """A keeper's own stopped share, from his season record. A shot on target
    is either saved or conceded, so ``saves + goals_conceded`` is the shots-
    faced denominator. None for outfielders and for a sample too thin to
    trust — the model then falls back to the league-typical rate rather than
    to a fluke."""
    if str(p.get("position") or "") != "GKP":
        return None
    saves, conceded = p.get("saves"), p.get("goals_conceded")
    if saves is None or conceded is None:
        return None
    from niches.soccer.models import save_rate
    try:
        return save_rate(saves, float(saves) + float(conceded))
    except (TypeError, ValueError):
        return None


# FPL reports season minutes; ~90 per appearance is the honest divisor for a
# starter-heavy sample and understates cameos (which the start rate corrects).
_MINUTES_PER_APP = 90.0


def _appearances(minutes: float) -> int:
    return int(round(minutes / _MINUTES_PER_APP)) if minutes else 0


def _start_rate(p: dict, apps: int):
    starts = p.get("starts")
    if starts is None or not apps:
        return None
    try:
        return max(0.0, min(1.0, float(starts) / float(apps)))
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _calendar(fixtures: list) -> dict:
    """``{team_id: [kickoff_iso, ...]}`` — the congestion raw material."""
    cal: dict = {}
    for f in fixtures or []:
        if f.get("record_type") != "fixture":
            continue
        for key in ("home_team_id", "away_team_id"):
            tid = f.get(key)
            if tid is not None and f.get("kickoff_time"):
                cal.setdefault(tid, []).append(f["kickoff_time"])
    return cal


def _team_id_for(name, teams: dict):
    """Map an ESPN club name onto an FPL team id by normalized name — the one
    cross-source join this sport needs."""
    key = _norm(name)
    if not key:
        return None
    for tid, t in (teams or {}).items():
        for candidate in (t.get("name"), t.get("short_name")):
            c = _norm(candidate)
            if c and (c == key or c in key or key in c):
                return tid
    return None


def _norm(text) -> str:
    return "".join(ch for ch in str(text or "").lower() if ch.isalnum())


def _fpl(source, query: dict) -> list:
    try:
        return source.get(query) or []
    except Exception:  # noqa: BLE001 — a cold source ≠ a crash
        log.info("epl: FPL read failed for %s", query.get("kind"))
        return []
