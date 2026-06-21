"""Settle delivered theses against reality — the feedback half of self-learning.

Single responsibility: find theses whose game has gone FINAL, read each subject's
actual box-score line, and stamp the thesis win/loss in the ledger. That settled
record is what the generator reads back to temper its conviction per thesis type.

It composes the pieces, owning none of them: the slate decides finality, the data
source fetches the box score, ``thesis_outcomes`` decides win/loss, and the repo
persists. Best-effort: an unresolved player or missing box score leaves a thesis
pending (never mis-settled on partial, in-progress stats) and never raises.
"""

from __future__ import annotations

import logging

from niches.mlb.slate import FINAL
from niches.mlb.thesis_outcomes import settle_thesis

log = logging.getLogger(__name__)


def settle_due_theses(memory, slate, context, max_games: int = 25) -> int:
    """Settle every pending thesis for today's FINAL games. Returns the count
    settled this pass. Only games the slate reports FINAL are touched, so a thesis
    is never settled on an in-progress line."""
    repo = getattr(memory, "mlb_thesis", None)
    api = context.get("mlb_stats_api") if context else None
    if repo is None or api is None \
            or not hasattr(api, "get_player_game_stats"):
        return 0

    try:
        final_pks = {g.get("game_id") for g in slate.games()
                     if slate.game_state(g) == FINAL}
    except Exception as exc:  # noqa: BLE001 — empty slate is valid
        log.info("mlb thesis settle: slate unavailable: %s", exc)
        return 0
    if not final_pks:
        return 0

    settled = 0
    for pk in repo.pending_game_pks()[:max_games]:
        if pk not in final_pks:
            continue
        for row in repo.pending_for_game(pk):
            pid = row.get("player_id")
            if not pid:
                continue
            try:
                stats = api.get_player_game_stats(pk, pid)
            except Exception as exc:  # noqa: BLE001 — leave it pending
                log.info("mlb thesis settle: box score %s/%s failed: %s",
                         pk, pid, exc)
                continue
            if not stats:
                continue
            won, actual = settle_thesis(row, stats)
            if won is None:
                continue
            try:
                repo.settle(row["id"], won, actual)
                settled += 1
            except Exception:  # noqa: BLE001 — persistence best-effort
                log.exception("mlb thesis settle: persist failed for id=%s",
                              row.get("id"))
    if settled:
        log.info("mlb thesis settle: settled %d thesis outcome(s)", settled)
    return settled
