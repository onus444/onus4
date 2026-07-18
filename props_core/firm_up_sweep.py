"""The firm-up cutoff sweep — the once-per-scan I/O runner beside the pure rule.

Single responsibility: read one sport's still-unfirmed live angles from the
durable feed, ask the pure ``firm_up`` rule which are past the cutoff, and void
them. This is the store-driven backstop both niches call every scan; the timing
decision stays pure in ``props_core.firm_up`` and the persistence stays in the
output_feed repo — this only wires them together (the same split as the
attribution cycle). Best-effort: a failure logs and the next scan retries.
"""

from __future__ import annotations

import logging

from config import cfg_get

log = logging.getLogger(__name__)


def run_firm_up_sweep(memory, config, now: float, *, sport: str) -> int:
    """Void every still-unfirmed early read for ``sport`` whose game is at/after
    the firm-up cutoff (first_pitch − ``{sport}_firm_cutoff_minutes``).
    Returns the number voided (0 when nothing is due or the store isn't wired).
    Idempotent — firmed and already-void rows are never touched. Never raises."""
    repo = getattr(memory, "output_feed", None) if memory else None
    if repo is None:
        return 0
    try:
        from output_feed import invalidate_game_angles
        from props_core.firm_up import (FIRM_CUTOFF_MINUTES, VOID_UNFIRMED,
                                        angles_to_void)
        mins = float(cfg_get(config, f"{sport}_firm_cutoff_minutes",
                             FIRM_CUTOFF_MINUTES))
        ids = angles_to_void(repo.unfirmed_open_angles(sport), now,
                             minutes=mins)
        if not ids:
            return 0
        n = invalidate_game_angles(memory, ids, VOID_UNFIRMED)
        log.info("%s: firm-up cutoff voided %d unfirmed early read(s)",
                 sport, n)
        return n
    except Exception:  # noqa: BLE001 — the sweep is best-effort, never the scan
        log.exception("%s: firm-up sweep failed", sport)
        return 0
