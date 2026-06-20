"""Trade-fresh team resolution from today's lineups.

Single responsibility: answer "which team is this player on TODAY?" using the
day's confirmed lineups as the authority, so a mid-season trade doesn't leave the
prop pipeline pricing a hitter against his old club (the stale ``mlb_players``
store would). If the player is in a posted batting order for some team today,
that team wins; otherwise this abstains (returns None) and the caller falls back
to the remembered store team.

It speaks players, lineups, and team ids — no game resolution (prop_game's job),
no probabilities. Never raises.
"""

from __future__ import annotations

import logging
from typing import Optional

from niches.mlb.lineup import fetch_lineup
from niches.mlb.player_names import normalize_player_name

log = logging.getLogger(__name__)


def resolve_team_id(player: str, meta: dict, context: dict,
                    slate=None) -> Optional[int]:
    """The team id a player is in a posted lineup for today, or None.

    Scans today's slate; for each game with a posted batting order, looks for the
    player by id (preferred) or folded name. The first match's side gives the
    team. None when no lineup names the player (cards not posted yet, or the
    player isn't starting) — the caller then uses the store team."""
    if slate is None:
        return None
    name = normalize_player_name(player or "")
    pid = _int(meta.get("subject_player_id"))
    if not name and pid is None:
        return None
    try:
        games = slate.games()
    except Exception:  # noqa: BLE001 — a dead slate is just 'no override'
        return None
    for g in games or []:
        lineup = fetch_lineup(g.get("game_id"), context)
        if not lineup:
            continue
        for side_key, id_key in (("home", "home_id"), ("away", "away_id")):
            if _player_in_side(lineup.get(side_key) or {}, pid, name):
                tid = _int(g.get(id_key))
                if tid is not None:
                    log.debug("mlb roster_context: %r resolved to team %s via "
                              "today's lineup", player, tid)
                    return tid
    return None


def _player_in_side(side: dict, pid: Optional[int], name: str) -> bool:
    for entry in side.get("batting_order") or []:
        if pid is not None and _int(entry.get("player_id")) == pid:
            return True
        if name and normalize_player_name(entry.get("name") or "") == name:
            return True
    return False


def _int(value) -> Optional[int]:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None
