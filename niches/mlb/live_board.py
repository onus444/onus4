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

from core.angle_window import opens_at
from niches.mlb.board_intel import game_intel_bullets, prop_opportunity_line
from niches.mlb.candidate_ranker import rank_candidates, select_candidates
from niches.mlb.data_health import game_data_health
from niches.mlb.edge_display import compute_edge
from niches.mlb.labels import PLAYER_PROP_TYPES, bet_type_label
from niches.mlb.prop_game import resolve_prop_game
from niches.mlb.slate import FINAL, LIVE, PREGAME, SCHEDULED
from reporting.bet_instructions import placement_sentence
from venues.kalshi_links import kalshi_market_url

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
            # When this game's angles become publishable (first pitch minus the
            # delivery lead) — the shared rule, so an empty card can name the
            # time instead of leaving the reader waiting blind.
            "angles_open_at": opens_at(
                g.get("game_datetime"),
                (context or {}).get("mlb_angles_lead_minutes")),
            # Probable starters for the day's brief (the morning slate card shows
            # the pitching matchup so the operator can plan around it). Either may
            # be missing before lineups firm up.
            "home_pitcher": g.get("probable_pitcher_home"),
            "away_pitcher": g.get("probable_pitcher_away"),
            "state": state,
            "props": [],
        }
        order.append(pk)

    memory = context.get("memory") if context else None
    signals = _stored_signals(memory)
    theses_by_pk = _stored_theses(memory)
    previews_by_pk = _stored_previews(memory)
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

    all_props: list = []
    for pk in order:
        entry = games_by_pk[pk]
        entry["intel"] = game_intel_bullets(entry, context, signals)
        # The light early read (shown until the thesis supersedes it) and the
        # venue-agnostic angle verdict for this game (the product): its cards plus
        # a status so the board can show angles, a clear "no angles" + reason, or
        # neither (still pending → the early read carries it).
        entry["preview"] = previews_by_pk.get(str(pk))
        env = _theses_envelope(theses_by_pk.get(str(pk)))
        entry["theses"] = env["cards"]
        entry["theses_status"] = env["status"]
        entry["theses_reason"] = env["reason"]
        # Which data sources came through for this game (Statcast can be blocked)
        # so the operator can trust the angles at a glance.
        entry["data_health"] = game_data_health(entry, context)
        # Rank each game's props by soft-spot strength (model edge × conviction ×
        # confidence) so the strongest opportunities lead. ``actionable_props``
        # stays the actionable subset, now ordered best-first.
        ranked = rank_candidates(entry.get("props") or [])
        entry["props"] = ranked
        entry["actionable_props"] = [p for p in ranked if p.get("actionable")]
        all_props.extend(ranked)

    games = sorted((games_by_pk[pk] for pk in order),
                   key=lambda e: (_STATE_ORDER.get(e["state"], 9),
                                  str(e.get("game_datetime") or "")))
    # The slate-wide shortlist: the few highest-conviction soft spots across all
    # of today's games, capped per game and overall. This is what the 60-minute
    # delivery and the dashboard surface as "today's best bets".
    top_candidates = select_candidates(all_props)
    return {"as_of": now_fn(), "games": games,
            "unmatched_props": unmatched, "top_candidates": top_candidates}


def _match_game_pk(meta: dict, slate, context):
    """The game_pk the prop belongs to, or None. Reuses the same resolver the
    niche prices with, so the board groups exactly as the models did."""
    try:
        game, _patch = resolve_prop_game(meta, slate, context or {})
    except Exception:  # noqa: BLE001 — best-effort grouping
        return None
    return game.get("game_id") if game else None


def _stored_signals(memory) -> dict:
    if memory is None:
        return {}
    try:
        raw = memory.system.get_system_state("mlb_game_signals") or {}
    except Exception:  # noqa: BLE001
        return {}
    return raw if isinstance(raw, dict) else {}


def _stored_theses(memory) -> dict:
    """The delivered-theses cache (keyed by game_pk) the niche publishes, so the
    board can show each game's venue-agnostic angles. Empty when none/unavailable."""
    if memory is None:
        return {}
    try:
        raw = memory.system.get_system_state("mlb_game_theses") or {}
    except Exception:  # noqa: BLE001
        return {}
    return raw if isinstance(raw, dict) else {}


def _theses_envelope(raw) -> dict:
    """Normalize a game's cached angle record to ``{status, cards, reason}``.

    The niche caches a status envelope (ready/empty + reason). Tolerates a bare
    list from an older cache (treated as already-ready angles) and a missing entry
    (no verdict yet → status None, so the board falls back to the early read)."""
    if isinstance(raw, dict) and "cards" in raw:
        return {"status": raw.get("status"),
                "cards": raw.get("cards") or [],
                "reason": raw.get("reason") or ""}
    if isinstance(raw, list):
        return {"status": "ready" if raw else None, "cards": raw, "reason": ""}
    return {"status": None, "cards": [], "reason": ""}


def _stored_previews(memory) -> dict:
    """The light early-read cache (keyed by game_pk), shown on the board until a
    game's thesis is generated. Empty when none/unavailable."""
    if memory is None:
        return {}
    try:
        raw = memory.system.get_system_state("mlb_game_previews") or {}
    except Exception:  # noqa: BLE001
        return {}
    return raw if isinstance(raw, dict) else {}


def _prop_view(market: dict, meta: dict, memory) -> dict:
    """The operator-facing prop card: who, what prop + line, and the system's
    standing recommendation (side / probability / confidence)."""
    dec = None
    prices = None
    if memory is not None:
        try:
            dec = memory.decisions.get_latest_decision(market.get("market_id"))
        except Exception:  # noqa: BLE001 — decision is optional context
            dec = None
        try:
            prices = memory.get_latest_prediction(market.get("market_id"))
        except Exception:  # noqa: BLE001 — edge display is optional context
            prices = None
    dec = dec or {}
    direction = dec.get("direction")
    dir_up = str(direction or "").upper()
    actionable = dir_up in ("YES", "NO") and not meta.get("player_scratched")
    key_points = dec.get("key_points") or []
    summary = dec.get("summary") or ""
    quant_flags = dec.get("quant_flags") or []
    view = {
        "market_id": market.get("market_id"),
        "kalshi_url": kalshi_market_url(
            market.get("market_id") or "",
            series_ticker=market.get("series_ticker"),
            event_ticker=market.get("event_ticker")),
        "player": (meta.get("subject_player_name")
                   or meta.get("subject_player")),
        "market_type": meta.get("market_type"),
        "label": bet_type_label(meta.get("market_type")),
        "line": meta.get("threshold"),
        "direction": direction,
        "model_prob": dec.get("probability"),
        "confidence": dec.get("confidence"),
        "summary": summary,
        "key_points": key_points[:5],
        "quant_flags": quant_flags[:3],
        "intel": [],
        "actionable": actionable,
        "matched_game_pk": meta.get("matched_game_pk"),
    }
    # Edge vs the market line: implied prob from the last recorded price, model
    # prob from the decision, net edge on the chosen side. Operator sees WHY it's
    # bettable. Absent prices simply omit the edge fields.
    model_prob = dec.get("probability")
    implied = (prices or {}).get("implied_prob")
    edge = compute_edge(model_prob, implied, direction) if implied is not None \
        else {}
    if edge:
        view["implied_prob"] = edge["implied_prob"]
        view["net_edge"] = edge["net_edge"]
        view["edge_bps"] = edge["edge_bps"]
    elif (prices or {}).get("net_edge") is not None:
        # Fall back to the edge the engine recorded at decision time.
        view["net_edge"] = round(float(prices["net_edge"]), 4)
        view["edge_bps"] = int(round(float(prices["net_edge"]) * 10000))
    if actionable:
        view["opportunity"] = prop_opportunity_line(view)
        # Baby-terms placement sentence from the market-implied price: YES costs
        # ~implied, NO costs ~(1-implied). Same wording the Discord card uses.
        if implied is not None:
            cost = implied if dir_up == "YES" else (1.0 - float(implied))
            view["placement"] = placement_sentence(direction, cost)
    return view
