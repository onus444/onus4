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

from niches.mlb.game_disambiguation import disambiguate_game
from niches.mlb.labels import PITCHER_PROP_TYPES
from niches.mlb.player_knowledge import MLBPlayerKnowledge
from niches.mlb.player_names import normalize_player_name
from niches.mlb.roster_context import resolve_team_id

log = logging.getLogger(__name__)


def resolve_prop_game(meta: dict, slate, context: dict):
    """``(game, patch)`` for the prop in ``meta`` against ``slate``. ``(None, {})``
    when the player's game can't be found. Never raises."""
    player = meta.get("subject_player_name") or meta.get("subject_player")
    if not player:
        return None, {}
    try:
        if meta.get("market_type") in PITCHER_PROP_TYPES:
            return _resolve_for_pitcher(player, slate, meta)
        return _resolve_for_batter(player, meta, slate, context)
    except Exception:  # noqa: BLE001 — resolution is best-effort
        log.exception("mlb prop_game: resolve failed for %r", player)
        return None, {}


# ------------------------------------------------------------------- pitcher
def _resolve_for_pitcher(player: str, slate, meta: dict):
    candidates = slate.find_games_for_pitcher(player)
    game, flags = disambiguate_game(candidates, meta)
    if game is None:
        if flags:
            log.info("mlb prop_game: ambiguous game for pitcher %r — abstaining",
                     player)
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
    team_id = _batter_team_id(player, meta, context, slate)
    if not team_id:
        return None, {}
    candidates = slate.find_games_for_team(team_id)
    game, flags = disambiguate_game(candidates, meta)
    if game is None:
        if flags:
            log.info("mlb prop_game: ambiguous game for batter %r (team %s) — "
                     "abstaining", player, team_id)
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


def _batter_team_id(player: str, meta: dict, context: dict,
                    slate=None) -> Optional[int]:
    """The hitter's team id. A stamped value wins; otherwise roster_context
    resolves it from today's confirmed lineups (trade-fresh) first and the
    player-knowledge store only as a fallback. None when unknown (no lookup)."""
    # A stamped subject-player team wins; the ticker-derived subject_team_id
    # (resolved from the prop ticker's own short code) is the next authority —
    # both let us find the game without a lineup or stats lookup.
    stamped = meta.get("subject_player_team_id") or meta.get("subject_team_id")
    if stamped:
        try:
            return int(stamped)
        except (TypeError, ValueError):
            pass
    # Trade-aware: today's lineup is the authority on which team a player is on.
    tid = resolve_team_id(player, meta, context, slate)
    if tid:
        return tid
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
    # Stamp BOTH sides' team ids/names so the downstream layers that key off the
    # home park (weather reprice — game_signals._weather_sig reads
    # ``home_team_id``) and the board fire instead of silently no-op'ing. Without
    # this, the weather signal never resolved a stadium and reprice ignored
    # temperature/wind moves entirely.
    if game.get("home_id") is not None:
        patch["home_team_id"] = game.get("home_id")
    if game.get("away_id") is not None:
        patch["away_team_id"] = game.get("away_id")
    if game.get("home_team"):
        patch["home_team_name"] = game.get("home_team")
    if game.get("away_team"):
        patch["away_team_name"] = game.get("away_team")
    if game.get("venue"):
        patch["resolved_venue"] = game.get("venue")
    if game.get("game_datetime"):
        patch["game_datetime"] = game.get("game_datetime")
        patch["resolved_game_datetime"] = game.get("game_datetime")
    return patch
