"""Keeping the multi-season priors warm — the I/O half.

Single responsibility: decide which players still need their season history
fetched, fetch a bounded slice of them, and persist the folded result. The
weighting maths lives in ``player_history``; this module only gathers and
stores.

The cost problem, and why it isn't one. FPL's history endpoint is ONE request
per player and there are ~560 of them, which is far too many for a scan. Two
facts make it cheap anyway:

  * completed-season totals change **once a year**, so the fetch is cached
    hard and a player already in the store is never re-requested;
  * the store fills **incrementally** — a bounded slice per scan, persisted as
    it goes — so a cold start warms over a few hours instead of stalling one.

Until a player is in the store the squad falls back to FPL's bootstrap
totals, which is exactly today's behaviour: warming makes things better and
never worse.
"""

from __future__ import annotations

import logging
import time

from niches.soccer.player_history import weighted_priors

log = logging.getLogger(__name__)

# Players to fetch in one scan. Small enough to be invisible next to the rest
# of a scan's I/O, large enough to warm a 560-player league within a few hours.
MAX_FETCH_PER_PASS = 25
# Re-read a player's history after this long. Completed seasons don't change,
# so this only exists so a new season's rollover eventually lands.
REFRESH_AFTER_SECONDS = 7 * 86400.0


def state_key(sport: str) -> str:
    return f"{sport}_player_history"


def load(memory, sport: str) -> dict:
    """``{player_id: {totals, minutes, seasons, fetched_at}}``, or empty.
    Never raises — a cold store means the squad uses bootstrap totals."""
    if memory is None:
        return {}
    try:
        stored = memory.system.get_system_state(state_key(sport)) or {}
    except Exception:  # noqa: BLE001
        log.info("%s: player-history store read failed", sport)
        return {}
    return stored if isinstance(stored, dict) else {}


def priors_for(store: dict | None, player_id) -> dict | None:
    """One player's weighted priors, or None when he isn't in the store yet."""
    entry = (store or {}).get(str(player_id))
    return entry if isinstance(entry, dict) else None


def refresh(memory, sport: str, fpl_source, player_ids, now=None) -> dict:
    """Fetch and fold the history of players we don't have yet (or whose entry
    has gone stale), persist, and return the updated store.

    ``player_ids`` is who we actually care about — today's squads — so the
    warm-up spends its budget on players we are trying to price."""
    store = load(memory, sport)
    if memory is None or fpl_source is None:
        return store
    stamp = float(now if now is not None else time.time())

    pending = [pid for pid in _unique(player_ids)
               if _is_stale(store.get(str(pid)), stamp)]
    if not pending:
        return store

    fetched = 0
    for pid in pending[:MAX_FETCH_PER_PASS]:
        rows = _summary(fpl_source, pid, sport)
        if rows is None:
            continue                    # a failed read — try again next scan
        entry = weighted_priors(rows)
        entry["fetched_at"] = stamp
        store[str(pid)] = entry
        fetched += 1

    if not fetched:
        return store
    try:
        memory.system.set_system_state(state_key(sport), store)
        log.info("%s: player-history store warmed %d player(s), %d total "
                 "(%d still pending)", sport, fetched, len(store),
                 max(0, len(pending) - fetched))
    except Exception:  # noqa: BLE001
        log.exception("%s: player-history store write failed", sport)
    return store


def coverage(store: dict | None, player_ids) -> dict:
    """How much of today's squad has real season history behind it — the
    number that says whether this layer is doing its job."""
    ids = _unique(player_ids)
    warm = [pid for pid in ids if (store or {}).get(str(pid))]
    return {"players": len(ids), "with_history": len(warm),
            "rate": round(len(warm) / len(ids), 4) if ids else None}


# --------------------------------------------------------------------- internals

def _is_stale(entry, now: float) -> bool:
    if not isinstance(entry, dict):
        return True
    try:
        return (now - float(entry.get("fetched_at") or 0)) > REFRESH_AFTER_SECONDS
    except (TypeError, ValueError):
        return True


def _summary(fpl_source, player_id, sport: str):
    """The normalized element-summary rows for one player, or None when the
    read failed (distinct from an empty history, which is a real answer)."""
    try:
        return fpl_source.get({"kind": "element_summary",
                               "player_id": int(player_id)}) or []
    except Exception:  # noqa: BLE001 — one cold read ≠ a dead scan
        log.info("%s: history fetch failed for player %s", sport, player_id)
        return None


def _unique(player_ids) -> list:
    seen, out = set(), []
    for pid in player_ids or []:
        if pid is None or pid in seen:
            continue
        seen.add(pid)
        out.append(pid)
    return out
