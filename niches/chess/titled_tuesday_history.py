"""Titled Tuesday history — the empirical base-rate database.

Chess.com exposes finalized Titled Tuesday tournaments through its free public
API. This fetcher backfills the last ~52 events and stores per-player final
standings, which the tournament-winner model turns into empirical win rates by
rating tier — replacing the crude ``(per_round_p)^10`` formula that floored at
0.001 for everyone.

It is reachable only through the chess niche's context (the niche owns it and
passes it to its models); core/ never touches it directly.
"""

from __future__ import annotations

import datetime
import json as _json
import logging

from config import cfg_get

log = logging.getLogger(__name__)

# Chess.com tournament-id stems for the recurring Titled Tuesday events.
_EVENT_STEMS = {
    "late": "late-titled-tuesday-blitz-{date}",
    "early": "early-titled-tuesday-blitz-{date}",
}


class TitledTuesdayHistory:
    """Backfills + serves Titled Tuesday standings via the chess.com source."""

    def __init__(self, memory=None, chesscom=None, config=None) -> None:
        self.memory = memory
        self.chesscom = chesscom
        self.config = config

    # ------------------------------------------------------------------ API
    def backfill(self, weeks: int = 52) -> int:
        """Fetch and store any of the last ``weeks`` Titled Tuesdays we don't
        already have. Idempotent: stored events are skipped. Returns the count
        of events newly stored."""
        if self.memory is None or self.chesscom is None:
            return 0
        stored = 0
        for date in self._tuesday_dates(weeks):
            for event_type, stem in _EVENT_STEMS.items():
                if self.memory.has_tt_event(f"{date}:{event_type}"):
                    continue
                if self._fetch_and_store(date, event_type, stem.format(date=date)):
                    stored += 1
        if stored:
            log.info("titled_tuesday: backfilled %d events", stored)
        return stored

    def is_backfilled(self) -> bool:
        return self.memory is not None and self.memory.tt_event_count() > 0

    # ----------------------------------------------------------- internals
    def _fetch_and_store(self, date: str, event_type: str,
                         tournament_id: str) -> bool:
        try:
            results = self.chesscom.get_tournament_results(tournament_id)
        except Exception as exc:  # noqa: BLE001 — one missing event ≠ stop
            log.info("titled_tuesday: fetch %s failed: %s", tournament_id, exc)
            return False
        if not results:
            return False

        rows = []
        for r in results:
            handle = str(r.get("handle", "")).lower()
            if not handle:
                continue
            rating = r.get("rating_at_event")
            if rating is None:
                # Backfill from the bootstrapped crosswalk so the rating-tier
                # table is usable even though standings omit ratings.
                rating = self.memory.get_rating_for_handle(handle)
            rows.append({
                "handle": handle,
                "rating_at_event": rating,
                "final_place": r.get("final_place"),
                "score": r.get("score"),
            })
        if not rows:
            return False

        key = f"{date}:{event_type}"
        ranked = sorted(rows, key=lambda x: (x["final_place"] or 1_000_000))
        top_3 = [x["handle"] for x in ranked[:3]]
        self.memory.record_tt_event(
            event_date=key, event_type=event_type, field_size=len(rows),
            rounds=0, winner_handle=(top_3[0] if top_3 else None),
            top_3=top_3, raw_json=_json.dumps({"id": tournament_id},
                                              default=str))
        self.memory.record_tt_results(key, rows)
        return True

    def _tuesday_dates(self, weeks: int) -> list[str]:
        """ISO dates (YYYY-MM-DD) of the last ``weeks`` Tuesdays, newest first."""
        today = datetime.date.today()
        # Most recent Tuesday on or before today (Mon=0 ... Tue=1).
        offset = (today.weekday() - 1) % 7
        last_tuesday = today - datetime.timedelta(days=offset)
        return [(last_tuesday - datetime.timedelta(weeks=w)).isoformat()
                for w in range(max(0, weeks))]
