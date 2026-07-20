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


def feed_state_key(sport: str = "mlb") -> str:
    """The system_state key one sport's current-feed snapshot lives under. MLB
    keeps the original, frozen ``output_feed_v1`` key (the v1 consumer's URL of
    record); every other sport gets its own suffixed key alongside it."""
    return FEED_STATE_KEY if sport == "mlb" else f"{FEED_STATE_KEY}_{sport}"


def publish_game_angles(memory, game: dict, cards: list[dict], *,
                        final: bool = True, sport: str = "mlb",
                        stage_fn=None) -> int:
    """Durably publish one game's gate-passed angle cards, staged for timing.

    ``final`` is the publish decision (lineups confirmed, or first pitch imminent
    so this is the last call). When ``final`` every card publishes as a ``final``
    angle; otherwise only the stage-eligible cards publish EARLY as
    ``preliminary`` — the SAME good angle, honestly marked — and each matures IN
    PLACE to ``final`` under its stable ``angle_id`` on a later final publish (a
    buyer keeps the exact angle they unlocked). Idempotent per (game_pk, player,
    market_type): re-publishing never duplicates, only inserts a new angle or
    matures a preliminary one. Returns the number of cards published/matured; 0
    when the store isn't wired. Never raises.

    ``sport`` tags the rows and resolves the sport's graded ledger
    (``memory.{sport}_thesis``). ``stage_fn(cards, final) -> [(card, stage,
    pending)]`` is the sport's staging rule; MLB's lineup-aware stager is the
    default for sport='mlb', and a sport that passes none publishes everything
    at the ``final``-implied stage with no pending caveats."""
    repo = getattr(memory, "output_feed", None) if memory else None
    if repo is None or not cards:
        return 0
    caveat_text = None
    if stage_fn is None and sport == "mlb":
        from niches.mlb.staging import PRELIMINARY_CAVEAT, stage_cards
        stage_fn = stage_cards
        caveat_text = PRELIMINARY_CAVEAT
    elif stage_fn is None:
        def stage_fn(cs, final=True):  # noqa: ARG001 — uniform stager shape
            return [(c, "final" if final else "preliminary", []) for c in cs]
    thesis = getattr(memory, f"{sport}_thesis", None)
    from core.timefmt import now_utc, to_central
    now = now_utc()
    date_ct = to_central(now).date().isoformat()
    published_at = now.isoformat()
    n = 0
    for card, stage, pending in stage_fn(cards, final=final):
        try:
            ledger_id = thesis.ledger_id(
                card.get("game_pk"), card.get("player"),
                card.get("market_type")) if thesis else None
            caveat = None if stage == "final" else caveat_text
            repo.append_or_mature(angle_row(
                card, game, thesis_ledger_id=ledger_id, date_ct=date_ct,
                published_at=published_at, stage=stage, pending=pending,
                caveat=caveat, sport=sport))
            n += 1
        except Exception:  # noqa: BLE001 — one bad card ≠ skip the rest
            log.exception("output_feed: angle publish failed for %s",
                          card.get("player"))
    return n


def invalidate_game_angles(memory, angle_ids, reason: str) -> int:
    """Mark already-published angles dead (their subject fell out — e.g. a
    scratched starter — after we published). Buyer protection for the earlier
    publish: a buyer who unlocked the angle is told honestly instead of holding a
    call that can't come in. Idempotent per angle. Returns rows flipped; 0 when
    the store isn't wired. Never raises."""
    repo = getattr(memory, "output_feed", None) if memory else None
    if repo is None or not angle_ids:
        return 0
    from core.timefmt import now_utc
    at = now_utc().isoformat()
    n = 0
    for angle_id in angle_ids:
        try:
            if repo.invalidate(int(angle_id), reason, at):
                n += 1
        except Exception:  # noqa: BLE001 — one bad id ≠ skip the rest
            log.exception("output_feed: invalidate failed for angle %s",
                          angle_id)
    return n


def publish_results(memory, receipts: list[dict], *,
                    sport: str = "mlb") -> int:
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
                published_at=published_at, sport=sport))
            n += 1
        except Exception:  # noqa: BLE001 — one bad receipt ≠ skip the rest
            log.exception("output_feed: result append failed for angle %s",
                          rec.get("angle_id"))
    return n


def publish_feed_snapshot(memory, board: dict | None = None,
                          scan_interval_seconds: float | None = None,
                          sport: str = "mlb") -> None:
    """Assemble one sport's current feed document and write it to that sport's
    snapshot key (MLB keeps the frozen ``output_feed_v1``). Best-effort — never
    raises."""
    if memory is None:
        return
    try:
        # Advance the monotonic platform tally on this write path (the feed
        # READ never mutates state), then snapshot.
        from output_feed.platform_stats import bump_platform_stats
        bump_platform_stats(memory)
        feed = build_feed(memory, board=board,
                          scan_interval_seconds=scan_interval_seconds,
                          sport=sport)
        memory.system.set_system_state(feed_state_key(sport), feed)
    except Exception:  # noqa: BLE001 — the snapshot must never hurt the scan
        log.exception("output_feed: snapshot publish failed")
