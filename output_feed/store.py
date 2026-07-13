"""Read-only access to the published feed — the safe seam for the public server.

Single responsibility: open the engine's memory database READ-ONLY (``mode=ro``,
the same WAL-safe pattern the dashboard uses) and expose exactly the two reads
the public feed route needs: the latest ``output_feed_v1`` snapshot and one
game's published angles. It physically cannot write, so the public HTTP surface
can never mutate engine state — the §0 boundary enforced at the process level.

Self-contained on purpose (no niche, no dashboard imports) so the whole
``output_feed`` package stays portable.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager

from output_feed.publisher import feed_state_key
from output_feed.schema import FEED_VERSION, angle_view, result_view


class FeedReadStore:
    """Read-only reader over the engine's memory DB for the public feed route."""

    def __init__(self, memory_db_path: str) -> None:
        self._path = str(memory_db_path)

    @contextmanager
    def _ro(self):
        conn = sqlite3.connect(f"file:{self._path}?mode=ro", uri=True,
                               check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout=2000")
            conn.execute("PRAGMA query_only=1")
            yield conn
        finally:
            conn.close()

    def snapshot(self, sport: str = "mlb") -> dict:
        """The latest published feed document for one sport (MLB reads the
        frozen ``output_feed_v1`` key), or an empty-but-valid v1 doc when the
        engine hasn't published one yet (fresh DB / first scan / a sport not
        enabled)."""
        try:
            with self._ro() as conn:
                row = conn.execute(
                    "SELECT value_json FROM system_state WHERE key=?",
                    (feed_state_key(sport),)).fetchone()
        except sqlite3.Error:
            row = None
        if row and row["value_json"]:
            try:
                return json.loads(row["value_json"])
            except (json.JSONDecodeError, TypeError, ValueError):
                pass
        return {"feed_version": FEED_VERSION, "sport": sport, "games": [],
                "angles": [], "track_record": {},
                "bet_type_predictability": []}

    def angles_for_game(self, game_pk) -> list[dict]:
        """Every published angle for one game (the token-unlock unit), as
        consumer-facing records. Empty for an unknown game. Read-only."""
        if game_pk is None:
            return []
        try:
            with self._ro() as conn:
                rows = conn.execute(
                    "SELECT * FROM output_feed_angles WHERE game_pk=? "
                    "ORDER BY angle_id", (int(game_pk),)).fetchall()
        except (sqlite3.Error, ValueError, TypeError):
            return []
        return [angle_view(dict(r)) for r in rows]

    def results_for_game(self, game_pk) -> list[dict]:
        """Every settled receipt for one game (projected vs actual + the
        accuracy note), as consumer-facing records. Empty until the game
        settles. Read-only."""
        if game_pk is None:
            return []
        try:
            with self._ro() as conn:
                rows = conn.execute(
                    "SELECT * FROM output_feed_results WHERE game_pk=? "
                    "ORDER BY result_id", (int(game_pk),)).fetchall()
        except (sqlite3.Error, ValueError, TypeError):
            return []
        return [result_view(dict(r)) for r in rows]
