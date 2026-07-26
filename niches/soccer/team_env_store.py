"""Keeping the opponent-environment store current — the one I/O job.

Single responsibility: fold every newly-finished match into the durable
team-env store and persist it. The math lives in ``team_env`` (pure); this
module only decides WHICH matches still need recording, fetches their boxes,
and writes the result back to system state.

Why it's cheap: the box for a finished match is the same payload settlement
already reads, and ``record_match`` is idempotent by match id, so a match is
fetched once ever and re-scanning a day's finals costs nothing. A scan with
no new finals does no work at all.

Why it's separate from the build context: a day with no fixtures still has
YESTERDAY's finals to learn from, so the store must refresh even when the
slate is empty — which it wouldn't if this were folded into ``_build_ctx``.
"""

from __future__ import annotations

import logging

from niches.soccer.team_env import empty_store, record_match

log = logging.getLogger(__name__)

# Boxes to fetch in one pass. A full EPL matchday is 10 matches; the cap just
# stops a long outage from turning one scan into a hundred requests.
MAX_FETCH_PER_PASS = 12


def state_key(sport: str) -> str:
    return f"{sport}_team_env"


def load(memory, sport: str) -> dict:
    """The stored tally, or a cold one. Never raises — a dead store means the
    table builds empty and every factor reads neutral."""
    if memory is None:
        return empty_store()
    try:
        return memory.system.get_system_state(state_key(sport)) or empty_store()
    except Exception:  # noqa: BLE001 — a cold store ≠ a dead scan
        log.info("%s: team-env store read failed", sport)
        return empty_store()


def refresh(memory, sport: str, data, finished_games) -> dict:
    """Record every finished match we haven't seen yet, persist, and return
    the updated store. Idempotent: already-recorded matches are skipped
    without a fetch."""
    store = load(memory, sport)
    if memory is None or data is None:
        return store

    seen = set(store.get("seen") or [])
    pending = [g for g in finished_games or []
               if str((g or {}).get("game_id") or "")
               and str(g["game_id"]) not in seen]
    if not pending:
        return store

    before = len(seen)
    for game in pending[:MAX_FETCH_PER_PASS]:
        try:
            lines = data.box_player_lines(game.get("game_id"))
        except Exception:  # noqa: BLE001 — one bad box ≠ lose the pass
            log.info("%s: team-env box fetch failed for %s", sport,
                     game.get("game_id"))
            continue
        if not lines:
            continue                  # box not up yet — try again next scan
        store = record_match(store, game, lines)

    recorded = len(store.get("seen") or []) - before
    if recorded <= 0:
        return store
    try:
        memory.system.set_system_state(state_key(sport), store)
        log.info("%s: team-env store recorded %d match(es), %d total", sport,
                 recorded, len(store.get("seen") or []))
    except Exception:  # noqa: BLE001
        log.exception("%s: team-env store write failed", sport)
    return store
