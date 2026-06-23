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
        if in_delivery_window(g.get("game_datetime"), now, lead_min):
            # Angles and the (optional) Kalshi props list dedup INDEPENDENTLY: the
            # angles card waits for a definitive verdict (and so may push a scan or
            # two later than the props card), and neither blocks the other.
            angles_key = f"angles:{pk}"
            if angles_key not in state:
                spec = _angles_spec(g)
                if spec is not None:       # None == still pending → retry next scan
                    specs.append(spec)
                    new_marks[angles_key] = now
            if kalshi_on:
                props_key = f"props:{pk}"
                if props_key not in state:
                    specs.append({"embed": props_ready_embed(g, now),
                                  "priority": None})
                    new_marks[props_key] = now
        live_key = f"live:{pk}"
        if g.get("state") == LIVE and live_key not in state:
            specs.append({"embed": game_start_embed(g, "live"), "priority": None})
            new_marks[live_key] = now

    return specs, _merge_and_prune(state, new_marks, now)


def _angles_spec(game: dict) -> dict | None:
    """The one-time angles delivery for a game, from its cached verdict on the
    board (``theses`` + ``theses_status``): the angles card when ``ready``, a
    definitive "no angles" card (with the reason) when ``empty``, or ``None`` when
    still ``pending`` (nothing to push yet — the caller retries next scan). The
    angle CONTENT is built + cached by the niche; this only renders + times it."""
    status = game.get("theses_status")
    theses = game.get("theses") or []
    if status == "ready" and theses:
        return {"embed": thesis_card_embed(game, theses), "priority": None}
    if status == "empty":
        return {"embed": thesis_card_embed(game, [], game.get("theses_reason")),
                "priority": None}
    return None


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
