"""Game-driven delivery timing for MLB — what to push to Discord, and when.

Single responsibility: given today's live board and the current time, decide
which one-time deliveries are due this tick and produce the (de-duplicated)
delivery specs —

  * the **daily slate preview** (once per Central-time day, so the operator sees
    the day's games up front), and
  * per game, the **props-ready card** ~1 hour before first pitch (the full
    pipeline has priced and ranked that game's props by then), and the **now-live**
    card when it starts.

It owns the dedup bookkeeping (a small persisted state dict, pruned to ~2 days)
so each game delivers exactly once even across restarts, and the operator gets a
game's recommendations one game at a time, as each approaches first pitch. It
holds no data access and no pricing — the niche assembles the board; this only
times the pushes.
"""

from __future__ import annotations

from config import cfg_get
from niches.mlb.slate import FINAL, LIVE, game_start_epoch
from reporting.embeds.game_start import game_start_embed
from reporting.embeds.props_ready import props_ready_embed
from reporting.embeds.slate_preview import slate_preview_embed

# Persisted-state key for the last CT date the slate preview was sent.
_PREVIEW_KEY = "slate_preview_date"
# Per-game dedup marks older than this are pruned (keeps the state bounded).
_RETENTION_SECONDS = 48 * 3600
# Default minutes before first pitch to deliver a game's props.
_DEFAULT_LEAD_MINUTES = 60


def due_deliveries(board: dict, now: float, config, prev_state: dict,
                   today_ct: str, thesis_fn=None) -> tuple[list[dict], dict]:
    """Return ``(specs, new_state)``.

    ``specs`` is a list of ``{"embed", "priority"}`` ready for the reporter.
    ``new_state`` is the merged + pruned dedup dict the caller persists.
    ``thesis_fn(game) -> embed | None`` is an optional niche callback invoked once
    per game at the ~60-min mark to build that game's thesis card (the product);
    timing/dedup stay here, content generation stays in the niche. Never raises on
    well-formed inputs — the niche wraps the whole notification path in a guard."""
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
    for g in games:
        pk = g.get("game_pk")
        if pk is None:
            continue
        epoch = game_start_epoch(g.get("game_datetime"))
        pre_key = f"pregame:{pk}"
        if (epoch is not None and pre_key not in state
                and 0 < (epoch - now) / 60.0 <= lead_min):
            # Lead with the thesis card (the product, good on any book).
            if thesis_fn is not None:
                t_embed = thesis_fn(g)
                if t_embed:
                    specs.append({"embed": t_embed, "priority": None})
            # The props-ready card is the Kalshi-specific bet list — only useful
            # when the Kalshi pipeline is on. In thesis-only mode the thesis card
            # is the whole deliverable (operators bet wherever they want).
            if cfg_get(config, "kalshi_pipeline_enabled", False):
                specs.append({"embed": props_ready_embed(g, now),
                              "priority": None})
            new_marks[pre_key] = now
        live_key = f"live:{pk}"
        if g.get("state") == LIVE and live_key not in state:
            specs.append({"embed": game_start_embed(g, "live"), "priority": None})
            new_marks[live_key] = now

    return specs, _merge_and_prune(state, new_marks, now)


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
