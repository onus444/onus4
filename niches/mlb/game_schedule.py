"""Game-driven delivery timing for MLB — what to push to Discord, and when.

Single responsibility: given today's live board (whose games already carry their
cached angles) and the current time, decide which one-time Discord deliveries are
due this tick and produce the (de-duplicated) delivery specs —

  * the **daily slate preview** (once per Central-time day, so the operator sees
    the day's games up front), and
  * per game, the **thesis (angles) card** once its first pitch is within the
    lead window, and the **props-ready card** alongside it when the Kalshi
    pipeline is on, and the **now-live** card when it starts.

It owns the delivery-window predicate (``in_delivery_window``) and the dedup
bookkeeping (a small persisted state dict, pruned to ~2 days). The dedup mark is
**success-gated**: a game is only recorded as delivered once a real card was
pushed, so a game whose angles aren't ready yet is retried next scan rather than
silently marked done. It holds no data access and no pricing — the niche builds
and caches each game's angles onto the board; this only renders + times the
pushes.
"""

from __future__ import annotations

from config import cfg_get
from niches.mlb.slate import FINAL, LIVE, game_start_epoch
from reporting.embeds.game_start import game_start_embed
from reporting.embeds.props_ready import props_ready_embed
from reporting.embeds.slate_preview import slate_preview_embed
from reporting.embeds.thesis_card import thesis_card_embed

# Persisted-state key for the last CT date the slate preview was sent.
_PREVIEW_KEY = "slate_preview_date"
# Per-game dedup marks older than this are pruned (keeps the state bounded).
_RETENTION_SECONDS = 48 * 3600
# Default minutes before first pitch to deliver a game's angles.
_DEFAULT_LEAD_MINUTES = 60


def in_delivery_window(game_datetime, now: float, lead_min: float) -> bool:
    """True when a game's first pitch is within ``lead_min`` minutes ahead and
    has not yet started. The single source of truth for "this game is coming up
    soon enough to deliver its angles", shared by the niche's thesis refresh and
    this scheduler so both agree on exactly which games are in play."""
    epoch = game_start_epoch(game_datetime)
    if epoch is None:
        return False
    minutes_out = (epoch - now) / 60.0
    return 0 < minutes_out <= lead_min


def due_deliveries(board: dict, now: float, config, prev_state: dict,
                   today_ct: str) -> tuple[list[dict], dict]:
    """Return ``(specs, new_state)``.

    ``specs`` is a list of ``{"embed", "priority"}`` ready for the reporter.
    ``new_state`` is the merged + pruned dedup dict the caller persists. The angle
    content is read from each board game's ``theses`` (the niche builds + caches
    it); this only renders and times the push. Never raises on well-formed
    inputs — the niche wraps the whole notification path in a guard."""
    state = dict(prev_state) if isinstance(prev_state, dict) else {}
    specs: list[dict] = []
    new_marks: dict = {}
    games = board.get("games") or []

    # Daily slate preview: once per CT day, as soon as a slate exists. The niche
    # owns the slate semantics (which games to preview, in what order); the embed
    # just renders the list.
    if games and state.get(_PREVIEW_KEY) != today_ct:
        preview_games = sorted(
            (g for g in games if g.get("state") != FINAL),
            key=lambda g: str(g.get("game_datetime") or ""))
        if preview_games:
            specs.append({"embed": slate_preview_embed(preview_games),
                          "priority": None})
            new_marks[_PREVIEW_KEY] = today_ct

    lead_min = cfg_get(config, "mlb_game_alert_lead_minutes",
                       _DEFAULT_LEAD_MINUTES)
    kalshi_on = bool(cfg_get(config, "kalshi_pipeline_enabled", False))
    for g in games:
        pk = g.get("game_pk")
        if pk is None:
            continue
        pre_key = f"pregame:{pk}"
        if (pre_key not in state
                and in_delivery_window(g.get("game_datetime"), now, lead_min)):
            # Only dedup on a real delivery: if the angles aren't ready yet (empty
            # cards) and the Kalshi card isn't in play, nothing is pushed and the
            # game is left unmarked so the next scan retries it.
            if _append_pregame_specs(specs, g, now, kalshi_on):
                new_marks[pre_key] = now
        live_key = f"live:{pk}"
        if g.get("state") == LIVE and live_key not in state:
            specs.append({"embed": game_start_embed(g, "live"), "priority": None})
            new_marks[live_key] = now

    return specs, _merge_and_prune(state, new_marks, now)


def _append_pregame_specs(specs: list[dict], game: dict, now: float,
                          kalshi_on: bool) -> bool:
    """Append a game's pregame deliverables — the venue-agnostic thesis (angles)
    card, plus the Kalshi props-ready bet list when that pipeline is on — and
    return True when at least one card was appended. The thesis card is rendered
    from the game's already-built ``theses`` (cached by the niche); an empty list
    means the cast isn't resolvable yet, so no card is pushed (and, with Kalshi
    off, the caller retries next scan)."""
    pushed = False
    theses = game.get("theses") or []
    if theses:
        specs.append({"embed": thesis_card_embed(game, theses),
                      "priority": None})
        pushed = True
    if kalshi_on:
        specs.append({"embed": props_ready_embed(game, now), "priority": None})
        pushed = True
    return pushed


def _merge_and_prune(state: dict, new_marks: dict, now: float) -> dict:
    """Combine old + new marks, dropping numeric game marks older than the
    retention window. The preview date (a string) is always retained."""
    cutoff = now - _RETENTION_SECONDS
    merged: dict = {}
    for k, v in {**state, **new_marks}.items():
        if k == _PREVIEW_KEY:
            merged[k] = v
        elif isinstance(v, (int, float)) and v >= cutoff:
            merged[k] = v
    return merged
