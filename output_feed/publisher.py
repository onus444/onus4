"""The engine-side write path of the output_feed contract.

Single responsibility: push. ``publish_game_angles`` appends each gate-passed
angle card durably (immutable ``angle_id``); ``publish_feed_snapshot`` writes
the assembled current-feed document to the well-known ``output_feed_v1``
system_state key. Called by the MLB niche at its publication points; holds no
modeling logic and never raises (publication is best-effort — a feed hiccup
must never touch the analysis engine).
"""

from __future__ import annotations

import logging

from output_feed.reader import build_feed
from output_feed.schema import angle_row, result_row

log = logging.getLogger(__name__)

# The system_state key the current-feed snapshot lives under. Versioned in the
# key itself so a v2 can run alongside v1 during a consumer migration.
FEED_STATE_KEY = "output_feed_v1"


def publish_game_angles(memory, game: dict, cards: list[dict]) -> int:
    """Durably append one game's gate-passed angle cards. Idempotent per
    (game_pk, player, market_type) — re-publication never mutates or duplicates
    a row a consumer may already have revealed. Returns the number of cards
    processed; 0 when the store isn't wired. Never raises."""
    repo = getattr(memory, "output_feed", None) if memory else None
    if repo is None or not cards:
        return 0
    thesis = getattr(memory, "mlb_thesis", None)
    from core.timefmt import now_utc, to_central
    now = now_utc()
    date_ct = to_central(now).date().isoformat()
    published_at = now.isoformat()
    n = 0
    for card in cards:
        try:
            ledger_id = thesis.ledger_id(
                card.get("game_pk"), card.get("player"),
                card.get("market_type")) if thesis else None
            repo.append(angle_row(card, game, thesis_ledger_id=ledger_id,
                                  date_ct=date_ct, published_at=published_at))
            n += 1
        except Exception:  # noqa: BLE001 — one bad card ≠ skip the rest
            log.exception("output_feed: angle append failed for %s",
                          card.get("player"))
    return n


def publish_results(memory, receipts: list[dict]) -> int:
    """Durably append settled receipts to the contract. Each receipt dict is
    the niche's accuracy receipt plus its ``angle_id`` (and optionally
    ``thesis_ledger_id`` / ``settled_at``). Idempotent per angle_id — a receipt
    is immutable, published once. Returns rows processed. Never raises."""
    repo = getattr(memory, "output_feed", None) if memory else None
    if repo is None or not receipts:
        return 0
    from core.timefmt import now_utc
    published_at = now_utc().isoformat()
    n = 0
    for rec in receipts:
        try:
            angle_id = rec.get("angle_id")
            if not angle_id:
                continue
            repo.append_result(result_row(
                rec, angle_id=int(angle_id),
                thesis_ledger_id=rec.get("thesis_ledger_id"),
                settled_at=rec.get("settled_at"),
                published_at=published_at))
            n += 1
        except Exception:  # noqa: BLE001 — one bad receipt ≠ skip the rest
            log.exception("output_feed: result append failed for angle %s",
                          rec.get("angle_id"))
    return n


def publish_feed_snapshot(memory, board: dict | None = None,
                          scan_interval_seconds: float | None = None) -> None:
    """Assemble the current feed document and write it to ``output_feed_v1``.
    Best-effort — never raises."""
    if memory is None:
        return
    try:
        feed = build_feed(memory, board=board,
                          scan_interval_seconds=scan_interval_seconds)
        memory.system.set_system_state(FEED_STATE_KEY, feed)
    except Exception:  # noqa: BLE001 — the snapshot must never hurt the scan
        log.exception("output_feed: snapshot publish failed")
