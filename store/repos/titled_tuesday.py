"""Titled Tuesday history: per-event metadata, per-player standings, and the
empirical win-rate calibrations (per handle and per rating band) derived from
them. One bounded context — the chess-tournament track record."""

from __future__ import annotations

import json
from typing import Optional


class TitledTuesdayRepo:
    def __init__(self, db) -> None:
        self._db = db

    def record_tt_event(self, event_date: str, event_type: str,
                        field_size: int, rounds: int,
                        winner_handle: Optional[str], top_3: list,
                        raw_json: str = "") -> None:
        self._db.execute(
            "INSERT INTO titled_tuesday_events "
            "(event_date, event_type, field_size, rounds, winner_handle, "
            "top_3_handles, raw_json) VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(event_date) DO UPDATE SET event_type=excluded.event_type, "
            "field_size=excluded.field_size, rounds=excluded.rounds, "
            "winner_handle=excluded.winner_handle, "
            "top_3_handles=excluded.top_3_handles, raw_json=excluded.raw_json",
            (event_date, event_type, int(field_size or 0), int(rounds or 0),
             winner_handle, json.dumps(list(top_3 or []), default=str),
             raw_json[:200000]))

    def record_tt_results(self, event_date: str, results: list[dict]) -> None:
        """Bulk-insert per-player standings for one event. Each dict:
        {handle, rating_at_event, final_place, score}."""
        with self._db.transaction() as conn:
            for r in results:
                conn.execute(
                    "INSERT INTO titled_tuesday_results "
                    "(event_date, handle, rating_at_event, final_place, score) "
                    "VALUES (?,?,?,?,?) "
                    "ON CONFLICT(event_date, handle) DO UPDATE SET "
                    "rating_at_event=excluded.rating_at_event, "
                    "final_place=excluded.final_place, score=excluded.score",
                    (event_date, str(r.get("handle", "")).lower(),
                     r.get("rating_at_event"), r.get("final_place"),
                     r.get("score")))

    def tt_event_count(self) -> int:
        rows = self._db.query("SELECT COUNT(*) AS n FROM titled_tuesday_events")
        return int(rows[0]["n"]) if rows else 0

    def has_tt_event(self, event_date: str) -> bool:
        return bool(self._db.query(
            "SELECT 1 FROM titled_tuesday_events WHERE event_date=? LIMIT 1",
            (event_date,)))

    def get_tt_handle_winrate(self, handle: str) -> tuple[Optional[float], int]:
        """Empirical (win_rate, n_events) for one handle across stored TT
        events. A 'win' is final_place == 1."""
        if not handle:
            return (None, 0)
        rows = self._db.query(
            "SELECT final_place FROM titled_tuesday_results "
            "WHERE LOWER(handle)=LOWER(?) AND final_place IS NOT NULL", (handle,))
        if not rows:
            return (None, 0)
        wins = sum(1 for r in rows if int(r["final_place"]) == 1)
        return (wins / len(rows), len(rows))

    def get_tt_rating_band_winrate(self, rating: int, band: int = 50
                                   ) -> tuple[Optional[float], int]:
        """Historical (win_rate, n_entries) of players whose rating-at-event was
        within ``band`` of ``rating`` — the rating-tier calibration table,
        derived from stored data."""
        if rating is None:
            return (None, 0)
        rows = self._db.query(
            "SELECT final_place FROM titled_tuesday_results "
            "WHERE rating_at_event IS NOT NULL AND final_place IS NOT NULL "
            "AND rating_at_event BETWEEN ? AND ?",
            (int(rating) - band, int(rating) + band))
        if not rows:
            return (None, 0)
        wins = sum(1 for r in rows if int(r["final_place"]) == 1)
        return (wins / len(rows), len(rows))
