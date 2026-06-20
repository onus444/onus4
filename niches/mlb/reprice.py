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
        if pk is None:
            continue
        game = games_by_pk.get(pk) or {"game_id": pk}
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
