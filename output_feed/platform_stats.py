"""Real cumulative platform totals for the marketing homepage stat bar.

Single responsibility: the ONE honest, platform-wide (all sports, all time)
tally the site renders — angles baked, games analyzed, player performances —
plus a freshness label. Every number is a real COUNT over durable history, and
a monotonic HIGH-WATER MARK in system_state guarantees the "never regresses"
rule survives a purge or a DB restored from an older snapshot: the published
value is always ``max(live count, stored high-water)``.

Read and write are separated so the feed READ never mutates state:
- ``platform_stats(memory)`` computes the published object (read-only): the
  element-wise max of the live counts and the stored high-water.
- ``bump_platform_stats(memory)`` persists new highs (called on the scan's
  write path). Idempotent — it only ever raises the stored mark.

Cross-sport by construction (it sums every ``*_thesis`` ledger the memory
exposes), so a future sport is included the moment it registers its ledger,
and both feeds carry the identical object. A count that isn't real yet (zero)
is OMITTED — the site hides that one field and keeps the rest — never a guess.
"""

from __future__ import annotations

import logging
import time

log = logging.getLogger(__name__)

_HWM_KEY = "platform_stats_hwm"
# The cumulative counts this tallies — each a real COUNT over durable history.
_COUNTS = ("angles_baked", "games_analyzed", "player_performances")
UPDATED_LABEL = "Every day"


def platform_stats(memory, now_fn=time.time) -> dict:
    """The published ``platform_stats`` object — real cumulative totals, each
    the max of the live count and the stored high-water (so it can only grow).
    A zero/untrustworthy count is omitted (never fabricated). Never raises;
    returns just the label if nothing is countable yet."""
    live = _live_counts(memory)
    hwm = _stored_hwm(memory)
    out: dict = {}
    for key in _COUNTS:
        val = max(int(live.get(key, 0)), int(hwm.get(key, 0)))
        if val > 0:                       # omit an untrustworthy zero
            out[key] = val
    out["updated_label"] = UPDATED_LABEL
    updated_at = hwm.get("updated_at")
    out["last_updated"] = int((updated_at if updated_at else now_fn()) * 1000)
    return out


def bump_platform_stats(memory, now_fn=time.time) -> None:
    """Persist any new highs into the high-water mark (the scan write path).
    Only raises the stored counts — a live count that dropped (a purge) never
    lowers the mark. Best-effort; a failure just retries next scan."""
    if memory is None:
        return
    try:
        live = _live_counts(memory)
        hwm = dict(_stored_hwm(memory))
        changed = False
        for key in _COUNTS:
            cur = int(live.get(key, 0))
            if cur > int(hwm.get(key, 0)):
                hwm[key], changed = cur, True
        if changed:
            hwm["updated_at"] = now_fn()
            memory.system.set_system_state(_HWM_KEY, hwm)
    except Exception:  # noqa: BLE001 — the tally never hurts the scan
        log.exception("platform_stats: bump failed")


# --------------------------------------------------------------------- internals

def _live_counts(memory) -> dict:
    """The current real counts across all sports: published angles (one table,
    all sports) + summed player lines and distinct games over every ledger."""
    counts = {k: 0 for k in _COUNTS}
    try:
        feed_repo = getattr(memory, "output_feed", None)
        if feed_repo is not None:
            counts["angles_baked"] = feed_repo.count()
    except Exception:  # noqa: BLE001
        pass
    for repo in _thesis_repos(memory):
        try:
            counts["player_performances"] += repo.count()
            counts["games_analyzed"] += repo.distinct_games()
        except Exception:  # noqa: BLE001 — one sport's read never blocks the rest
            continue
    return counts


def _thesis_repos(memory) -> list:
    """Every sport's graded ledger the memory exposes — attributes named
    ``{sport}_thesis`` that can count. Discovery, so a future sport is tallied
    the moment it registers, with no edit here."""
    repos = []
    for name in dir(memory):
        if not name.endswith("_thesis"):
            continue
        repo = getattr(memory, name, None)
        if repo is not None and hasattr(repo, "count") \
                and hasattr(repo, "distinct_games"):
            repos.append(repo)
    return repos


def _stored_hwm(memory) -> dict:
    try:
        raw = memory.system.get_system_state(_HWM_KEY)
    except Exception:  # noqa: BLE001
        return {}
    return raw if isinstance(raw, dict) else {}
