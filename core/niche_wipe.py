"""Full niche wipe — the cross-store 'start completely fresh' operation.

Single responsibility: clear EVERY trace of one niche across the stores that hold
its state, in one place, so the CLI and the dashboard command share identical
behavior. It composes the per-store purges (each store owns its own deletes):
  * market-memory: ``memory.maintenance.purge_niche`` (all niche-scoped tables)
  * ledger: ``ledger.purge_niche`` (predictions, intents, orders, fills, outcomes)
  * MLB-only stores (when niche == 'mlb'): the player and ticker-pattern tables,
    which have no niche column and are MLB-exclusive by design.

This is an operator-only, irreversible action; callers gate it behind explicit
confirmation. It holds no SQL of its own — only the composition + a per-store
row-count report so the wipe is transparent.
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)


def wipe_niche(memory, ledger, niche: str) -> dict:
    """Hard-wipe ``niche`` across memory, ledger, and any niche-owned tables.
    Returns ``{"memory": {...}, "ledger": {...}, "mlb": {...}}`` row counts.
    Raises ValueError on an empty niche."""
    if not niche:
        raise ValueError("niche is required")

    report: dict = {}
    report["memory"] = memory.maintenance.purge_niche(niche)
    report["ledger"] = ledger.purge_niche(niche) if ledger is not None else {}

    if niche == "mlb":
        mlb: dict = {}
        for attr, table in (("mlb_players", "mlb_players"),
                            ("mlb_ticker_patterns", "mlb_ticker_patterns"),
                            ("mlb_matchup", "mlb_matchup_history")):
            repo = getattr(memory, attr, None)
            if repo is not None and hasattr(repo, "purge_all"):
                mlb[table] = repo.purge_all()
        report["mlb"] = mlb

    total = sum(sum(part.values()) for part in report.values() if part)
    log.warning("niche_wipe: hard-wiped %r across stores (%d rows)", niche, total)
    return report
