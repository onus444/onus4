"""Today's MLB games joined with the props the system has identified.

Single responsibility: assemble one JSON-serializable "live board" — the day's
games (with their live/pregame/final state and first-pitch time) and, grouped
under each, the player-prop bets the system is currently following with its
standing recommendation. It is the shared source of truth for BOTH the game-start
Discord notifications (which read the board to know what to attach to a starting
game) and the dashboard's live-games panel (which renders the board the niche
writes to system_state).

It owns no prediction math (the models' job), no ticker parsing (the parser's
job), and no game-state logic (the slate's job) — it only joins the slate to the
followed markets + their standing decisions. Never raises: any unresolved game or
prop degrades to an absent field, never a crash, so a board is always renderable.
"""

from __future__ import annotations

import logging
import time

from niches.mlb.labels import PLAYER_PROP_TYPES, bet_type_label
from niches.mlb.prop_game import resolve_prop_game
from niches.mlb.slate import FINAL, LIVE, PREGAME, SCHEDULED

log = logging.getLogger(__name__)

# Board ordering: most actionable first (live, then about-to-start, then later,
# then done). Mirrors how an operator scans the slate.
_STATE_ORDER = {LIVE: 0, PREGAME: 1, SCHEDULED: 2, FINAL: 3}


def build_live_board(slate, followed_markets, context,
                     now_fn=time.time) -> dict:
    """``{"as_of", "games": [...], "unmatched_props": [...]}`` for today.

    ``followed_markets`` are the niche's currently-followed market rows (each with
    a parsed ``metadata`` dict). ``context`` is the niche predict context (carries
    ``memory`` for the standing decision and the data sources prop-game resolution
    needs). Best-effort throughout."""
    games_by_pk: dict = {}
    order: list = []
    try:
        slate_games = slate.games()
    except Exception as exc:  # noqa: BLE001 — empty slate is valid
        log.info("mlb live_board: slate unavailable: %s", exc)
        slate_games = []

    for g in slate_games:
        pk = g.get("game_id")
        if pk is None or pk in games_by_pk:
            continue
        try:
            state = slate.game_state(g)
        except Exception:  # noqa: BLE001
            state = SCHEDULED
        games_by_pk[pk] = {
            "game_pk": pk,
            "home_team": g.get("home_team"),
            "away_team": g.get("away_team"),
            "home_id": g.get("home_id"),
            "away_id": g.get("away_id"),
            "venue": g.get("venue"),
            "game_datetime": g.get("game_datetime"),
            "state": state,
            "props": [],
        }
        order.append(pk)

    memory = context.get("memory") if context else None
    unmatched: list = []
    for m in followed_markets or []:
        meta = m.get("metadata") or {}
        if meta.get("market_type") not in PLAYER_PROP_TYPES:
            continue
        prop = _prop_view(m, meta, memory)
        pk = _match_game_pk(meta, slate, context)
        if pk is not None and pk in games_by_pk:
            games_by_pk[pk]["props"].append(prop)
        else:
            unmatched.append(prop)

    games = sorted((games_by_pk[pk] for pk in order),
                   key=lambda e: (_STATE_ORDER.get(e["state"], 9),
                                  str(e.get("game_datetime") or "")))
    return {"as_of": now_fn(), "games": games, "unmatched_props": unmatched}


def _match_game_pk(meta: dict, slate, context):
    """The game_pk the prop belongs to, or None. Reuses the same resolver the
    niche prices with, so the board groups exactly as the models did."""
    try:
        game, _patch = resolve_prop_game(meta, slate, context or {})
    except Exception:  # noqa: BLE001 — best-effort grouping
        return None
    return game.get("game_id") if game else None


def _prop_view(market: dict, meta: dict, memory) -> dict:
    """The operator-facing prop card: who, what prop + line, and the system's
    standing recommendation (side / probability / confidence)."""
    dec = None
    if memory is not None:
        try:
            dec = memory.decisions.get_latest_decision(market.get("market_id"))
        except Exception:  # noqa: BLE001 — decision is optional context
            dec = None
    dec = dec or {}
    return {
        "market_id": market.get("market_id"),
        "player": (meta.get("subject_player_name")
                   or meta.get("subject_player")),
        "market_type": meta.get("market_type"),
        "label": bet_type_label(meta.get("market_type")),
        "line": meta.get("threshold"),
        "direction": dec.get("direction"),
        "model_prob": dec.get("probability"),
        "confidence": dec.get("confidence"),
    }
