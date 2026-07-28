"""Harvesting finished matches — one fetch pass, several learners.

Single responsibility: work out which finished matches nobody has recorded
yet, fetch each one's box EXACTLY ONCE, and hand it to every registered
recorder. All the maths belongs to the recorders; this module only gathers,
dispatches and persists.

Why it's shaped this way. Two different things learn from the same payload —
the per-stat opponent table and the per-player shot tally — and a third will
follow. Letting each own its fetching would multiply the requests, duplicate
the "which matches have I seen" bookkeeping, and drift apart. One pass, many
readers, is both cheaper and simpler.

Why it costs nothing. The box of a finished match is the same payload the
settlement already reads, and every recorder is idempotent by match id, so a
match is fetched once ever and a re-scan of yesterday's finals does no work.

Why it isn't part of the build context. A day with no fixtures still has
YESTERDAY's finals to learn from, so the harvest must run even when the slate
is empty — which it wouldn't if it were folded into ``_build_ctx``.

**The recorder contract.** A recorder is ``(name, record_fn, empty_fn)`` where
``record_fn(store, game, lines) -> store`` is pure and idempotent, and the
store it returns carries a ``seen`` list of the match ids already folded in.
Each recorder keeps its OWN seen list, so adding one later is safe: the
harvest re-fetches a box whenever *any* recorder still needs it.
"""

from __future__ import annotations

import logging

from niches.soccer import shot_history, team_env

log = logging.getLogger(__name__)

# Boxes to fetch in one pass. A full EPL matchday is 10 matches; the cap just
# stops a long outage from turning one scan into a hundred requests.
MAX_FETCH_PER_PASS = 12

# name → (record_fn, empty_fn). The name becomes the `{sport}_{name}` state
# key, so these strings are part of the stored contract — don't rename them.
RECORDERS = {
    "team_env": (team_env.record_match, team_env.empty_store),
    "shot_history": (shot_history.record_match, shot_history.empty_store),
}


def state_key(sport: str, recorder: str) -> str:
    return f"{sport}_{recorder}"


def load(memory, sport: str, recorder: str) -> dict:
    """One recorder's stored tally, or a cold one. Never raises — a dead store
    means that learner is simply cold, which every recorder handles."""
    _, empty = RECORDERS[recorder]
    if memory is None:
        return empty()
    try:
        return memory.system.get_system_state(state_key(sport, recorder)) \
            or empty()
    except Exception:  # noqa: BLE001 — a cold store ≠ a dead scan
        log.info("%s: %s store read failed", sport, recorder)
        return empty()


def harvest(memory, sport: str, data, finished_games) -> dict:
    """Record every finished match no recorder has seen yet. Returns
    ``{recorder: store}`` so a caller can use the fresh values immediately."""
    stores = {name: load(memory, sport, name) for name in RECORDERS}
    if memory is None or data is None:
        return stores

    pending = [g for g in finished_games or []
               if str((g or {}).get("game_id") or "")
               and any(str(g["game_id"]) not in _seen(stores[name])
                       for name in RECORDERS)]
    if not pending:
        return stores

    changed: set = set()
    for game in pending[:MAX_FETCH_PER_PASS]:
        lines = _box(data, game, sport)
        if not lines:
            continue                  # box not up yet — try again next scan
        for name, (record, _empty) in RECORDERS.items():
            before = len(_seen(stores[name]))
            try:
                stores[name] = record(stores[name], game, lines)
            except Exception:  # noqa: BLE001 — one bad recorder ≠ lose the rest
                log.exception("%s: %s recorder failed on %s", sport, name,
                              game.get("game_id"))
                continue
            if len(_seen(stores[name])) > before:
                changed.add(name)

    for name in changed:
        _persist(memory, sport, name, stores[name])
    return stores


# --------------------------------------------------------------------- internals

def _persist(memory, sport: str, recorder: str, store: dict) -> None:
    try:
        memory.system.set_system_state(state_key(sport, recorder), store)
        log.info("%s: %s store now holds %d match(es)", sport, recorder,
                 len(_seen(store)))
    except Exception:  # noqa: BLE001
        log.exception("%s: %s store write failed", sport, recorder)


def _box(data, game: dict, sport: str):
    try:
        return data.box_player_lines(game.get("game_id"))
    except Exception:  # noqa: BLE001 — one bad box ≠ lose the pass
        log.info("%s: harvest box fetch failed for %s", sport,
                 game.get("game_id"))
        return []


def _seen(store) -> list:
    seen = (store or {}).get("seen")
    return seen if isinstance(seen, list) else []
