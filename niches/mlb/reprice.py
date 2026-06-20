"""Game-time re-price trigger — re-predict when material signals change.

Single responsibility: persist per-game fingerprints in system_state, detect
material changes (lineup post, scratch, weather, umpire), and return the
followed market ids that need a fresh predict pass this scan.
"""

from __future__ import annotations

import logging
import time

from config import cfg_get
from niches.mlb.game_signals import compute_fingerprint, fingerprint_changed
from niches.mlb.labels import PLAYER_PROP_TYPES
from niches.mlb.prop_game import resolve_prop_game

log = logging.getLogger(__name__)

_SIGNALS_KEY = "mlb_game_signals"
_REPREDICT_KEY = "mlb_repredict_queue"


def check_and_queue_repredicts(memory, slate, followed_markets, context,
                               config) -> list[str]:
    """Update stored fingerprints; return market_ids needing re-predict."""
    if not cfg_get(config, "mlb_game_signal_reprice_enabled", True):
        return []
    if memory is None:
        return []
    stored = memory.system.get_system_state(_SIGNALS_KEY) or {}
    if not isinstance(stored, dict):
        stored = {}
    queued: list[str] = []
    new_stored = dict(stored)
    now = time.time()
    games_by_pk = {g.get("game_id"): g for g in (slate.games() if slate else [])}

    for m in followed_markets or []:
        meta = m.get("metadata") or {}
        if meta.get("market_type") not in PLAYER_PROP_TYPES:
            continue
        pk = meta.get("matched_game_pk")
        game = games_by_pk.get(pk) if pk is not None else None
        if game is None:
            # No persisted (or no longer matching) game — re-resolve from the
            # slate so a prop discovered before its game posted, or one whose
            # metadata never persisted, still gets a live fingerprint instead of
            # being silently skipped every cycle.
            game = _reresolve_game(meta, slate, context)
            if game is None:
                continue
            pk = game.get("game_id")
            if pk is None:
                continue
        elif not isinstance(game, dict):
            game = {"game_id": pk}
        fp = compute_fingerprint(game, meta, context)
        old = stored.get(str(pk))
        if fingerprint_changed(old, fp):
            mid = m.get("market_id")
            if mid:
                queued.append(mid)
                log.info("mlb reprice: material signal change game_pk=%s market=%s",
                         pk, mid)
        new_stored[str(pk)] = {**fp, "updated_at": now}

    # Prune entries older than 48h.
    cutoff = now - 48 * 3600
    new_stored = {k: v for k, v in new_stored.items()
                  if isinstance(v, dict) and (v.get("updated_at") or 0) >= cutoff}
    try:
        memory.system.set_system_state(_SIGNALS_KEY, new_stored)
        if queued:
            memory.system.set_system_state(_REPREDICT_KEY, {
                "market_ids": queued, "queued_at": now})
    except Exception:  # noqa: BLE001
        log.exception("mlb reprice: failed to persist signals")
    return queued


def _reresolve_game(meta: dict, slate, context: dict):
    """Best-effort fresh game resolution for a followed prop whose
    matched_game_pk isn't on (or no longer matches) today's slate. None when it
    can't be associated (off-slate / ambiguous DH) — never raises."""
    if slate is None:
        return None
    try:
        game, _patch = resolve_prop_game(meta, slate, context or {})
    except Exception:  # noqa: BLE001 — re-resolution is best-effort
        return None
    return game
