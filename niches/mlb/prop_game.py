"""Associate a player prop to its scheduled game.

Single responsibility: given a prop market's metadata and today's slate, find the
game the named player is in and produce a metadata PATCH stamping the side facts
the matchup layer and models need — opponent team id/name, home/away, venue,
start time, and (for batter props) the opposing probable starter. Returns the
matched game (so the niche can gate on its live/pregame state) and the patch, or
``(None, {})`` when no game resolves.

It speaks players, teams, and games — not ticker formats (the parser's job),
opposing stat lines (the matchup layer's job), or probabilities (the models').
"""

from __future__ import annotations

import logging
from typing import Optional

from niches.mlb.labels import PITCHER_PROP_TYPES
from niches.mlb.player_knowledge import MLBPlayerKnowledge
from niches.mlb.player_names import normalize_player_name

log = logging.getLogger(__name__)


def resolve_prop_game(meta: dict, slate, context: dict):
    """``(game, patch)`` for the prop in ``meta`` against ``slate``. ``(None, {})``
    when the player's game can't be found. Never raises."""
    player = meta.get("subject_player_name") or meta.get("subject_player")
    if not player:
        return None, {}
    try:
        if meta.get("market_type") in PITCHER_PROP_TYPES:
            return _resolve_for_pitcher(player, slate)
        return _resolve_for_batter(player, meta, slate, context)
    except Exception:  # noqa: BLE001 — resolution is best-effort
        log.exception("mlb prop_game: resolve failed for %r", player)
        return None, {}


# ------------------------------------------------------------------- pitcher
def _resolve_for_pitcher(player: str, slate):
    game = slate.find_game_for_pitcher(player)
    if game is None:
        return None, {}
    is_home = (normalize_player_name(game.get("probable_pitcher_home") or "")
               == normalize_player_name(player))
    opp = slate.opponent_of(game, is_home=is_home)
    patch = {
        "subject_player_team_id": (game.get("home_id") if is_home
                                   else game.get("away_id")),
        "opponent_team_id": opp.get("team_id"),
        "opponent_team_name": opp.get("name"),
        "is_home": is_home,
    }
    patch.update(_common_game_patch(game))
    return game, patch


# -------------------------------------------------------------------- batter
def _resolve_for_batter(player: str, meta: dict, slate, context: dict):
    team_id = _batter_team_id(player, meta, context)
    game = slate.find_game_for_team(team_id) if team_id else None
    if game is None:
        return None, {}
    is_home = game.get("home_id") == team_id
    opp = slate.opponent_of(game, is_home=is_home)
    # The batter faces the OTHER side's probable starter.
    if is_home:
        opp_pitcher = game.get("probable_pitcher_away")
        opp_pitcher_id = game.get("probable_pitcher_away_id")
    else:
        opp_pitcher = game.get("probable_pitcher_home")
        opp_pitcher_id = game.get("probable_pitcher_home_id")
    patch = {
        "subject_player_team_id": team_id,
        "opponent_team_id": opp.get("team_id"),
        "opponent_team_name": opp.get("name"),
        "is_home": is_home,
        "probable_pitcher_opponent": opp_pitcher,
        "probable_pitcher_opponent_id": opp_pitcher_id,
    }
    patch.update(_common_game_patch(game))
    return game, patch


def _batter_team_id(player: str, meta: dict, context: dict) -> Optional[int]:
    """The hitter's team id: a stamped value wins, else the player-knowledge
    store's remembered team for the name. None when unknown (no game lookup)."""
    stamped = meta.get("subject_player_team_id")
    if stamped:
        try:
            return int(stamped)
        except (TypeError, ValueError):
            pass
    memory = context.get("memory")
    repo = getattr(memory, "mlb_players", None) if memory else None
    if repo is None:
        return None
    know = MLBPlayerKnowledge(repo, context.get("mlb_stats_api"))
    know.resolve_id(player, position=None)  # remembers the name + any team
    stored = repo.get_by_name(normalize_player_name(player))
    tid = stored.get("team_id") if isinstance(stored, dict) else None
    try:
        return int(tid) if tid else None
    except (TypeError, ValueError):
        return None


def _common_game_patch(game: dict) -> dict:
    patch = {"matched_game_pk": game.get("game_id")}
    if game.get("venue"):
        patch["resolved_venue"] = game.get("venue")
    if game.get("game_datetime"):
        patch["game_datetime"] = game.get("game_datetime")
        patch["resolved_game_datetime"] = game.get("game_datetime")
    return patch
