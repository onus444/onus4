"""Full niche wipe — the cross-store 'start completely fresh' operation.

Single responsibility: clear EVERY trace of one niche across the stores that hold
its state, in one place, so the CLI and the dashboard command share identical
behavior. It composes the per-store purges (each store owns its own deletes):
  * market-memory: ``memory.maintenance.purge_niche`` (all niche-scoped tables)
  * ledger: ``ledger.purge_niche`` (predictions, intents, orders, fills, outcomes)
  * MLB-only stores (when niche == 'mlb'): the player, ticker-pattern, matchup-
    history, and thesis-ledger tables — all niche-less, MLB-exclusive by design.
  * MLB-only system_state snapshots (board, delivery dedup, cached theses + early
    reads, win-rates, signals, reprice queue, settlement-audit findings) — keyed
    strings with no niche column, dropped explicitly. Leaving the delivery dedup
    behind would otherwise suppress the next day's slate + thesis cards.

This is an operator-only, irreversible action; callers gate it behind explicit
confirmation. It holds no SQL of its own — only the composition + a per-store
row-count report so the wipe is transparent.
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)

# MLB-owned system_state keys with no niche column — cleared on a full MLB wipe
# so nothing stale (board, delivery dedup, theses, win-rates) survives.
_MLB_STATE_KEYS = (
    "mlb_live_board", "mlb_game_alerts", "mlb_game_theses", "mlb_game_previews",
    "mlb_thesis_winrates", "mlb_game_signals", "mlb_repredict_queue",
    "mlb_settlement_audit", "output_feed_v1", "mlb_clv_graded",
)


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
        # output_feed_angles goes too: the published rows reference the thesis
        # ledger being purged, and a wipe means the public history restarts.
        for attr, table in (("mlb_players", "mlb_players"),
                            ("mlb_ticker_patterns", "mlb_ticker_patterns"),
                            ("mlb_matchup", "mlb_matchup_history"),
                            ("mlb_thesis", "mlb_thesis_ledger"),
                            ("output_feed", "output_feed_angles")):
            repo = getattr(memory, attr, None)
            if repo is not None and hasattr(repo, "purge_all"):
                mlb[table] = repo.purge_all()
        # Drop the MLB-owned system_state snapshots (no niche column of their own).
        cleared = 0
        for key in _MLB_STATE_KEYS:
            try:
                cleared += memory.system.delete_system_state(key)
            except Exception:  # noqa: BLE001 — best-effort; a missing key is fine
                log.exception("niche_wipe: clearing system_state %r failed", key)
        mlb["system_state_keys"] = cleared
        report["mlb"] = mlb

    total = sum(sum(part.values()) for part in report.values() if part)
    log.warning("niche_wipe: hard-wiped %r across stores (%d rows)", niche, total)
    return report
