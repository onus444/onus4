"""Published output-feed angles — the durable, append-only half of the
``output_feed`` publication contract.

One bounded context: every gate-passed angle the engine ever published, each
with a stable ``angle_id`` an external consumer (Parlay Bay) can key
reveal-state/billing to. Rows are immutable: ``append`` is INSERT OR IGNORE on
the (game_pk, player, market_type) identity, so a re-published game never
mutates or duplicates what a consumer already saw.

The repo holds NO schema/feed-assembly logic (that's ``output_feed/``) — just
SQL. Callers pass already-shaped rows (see ``output_feed.schema.angle_row``).
"""

from __future__ import annotations

from typing import Optional

# The insertable columns, in one place so append() and the schema builder can't
# drift apart silently.
COLUMNS = (
    "feed_version", "game_pk", "date_ct", "home_team", "away_team",
    "first_pitch", "player", "player_id", "player_team", "market_type",
    "bet_type_label", "side", "line", "threshold_mode", "line_label",
    "headline", "model_prob", "confidence", "confidence_tier", "strength",
    "market_verdict", "predictability_tier", "predictability_score",
    "reasons_json", "thesis_ledger_id", "validation_gated", "published_at",
)


class OutputFeedRepo:
    def __init__(self, db) -> None:
        self._db = db

    def append(self, row: dict) -> None:
        """Persist one published angle. Idempotent per (game_pk, player,
        market_type) — a published angle is immutable. Requires ``player``,
        ``market_type``, ``side``, ``published_at``."""
        if not (row.get("player") and row.get("market_type")
                and row.get("side") and row.get("published_at")):
            return
        cols = ", ".join(COLUMNS)
        marks = ",".join("?" * len(COLUMNS))
        self._db.execute(
            f"INSERT OR IGNORE INTO output_feed_angles ({cols}) "
            f"VALUES ({marks})",
            tuple(row.get(c) for c in COLUMNS))

    def angles_for_date(self, date_ct: str) -> list[dict]:
        """Every published angle for one CT date, publication order. Pure read."""
        if not date_ct:
            return []
        rows = self._db.query(
            "SELECT * FROM output_feed_angles WHERE date_ct=? ORDER BY angle_id",
            (str(date_ct),))
        return [dict(r) for r in rows]

    def get_angle(self, angle_id: int) -> Optional[dict]:
        """One published angle by its stable id, or None."""
        rows = self._db.query(
            "SELECT * FROM output_feed_angles WHERE angle_id=? LIMIT 1",
            (int(angle_id),))
        return dict(rows[0]) if rows else None

    def angles_for_game(self, game_pk) -> list[dict]:
        """Every published angle for one game (the token-unlock unit), publication
        order. Empty for an unknown/None game. Pure read."""
        if game_pk is None:
            return []
        rows = self._db.query(
            "SELECT * FROM output_feed_angles WHERE game_pk=? ORDER BY angle_id",
            (int(game_pk),))
        return [dict(r) for r in rows]

    def recent(self, limit: int = 200) -> list[dict]:
        """Most recently published angles, newest first. Pure read."""
        rows = self._db.query(
            "SELECT * FROM output_feed_angles ORDER BY angle_id DESC LIMIT ?",
            (int(max(1, limit)),))
        return [dict(r) for r in rows]

    def count(self) -> int:
        return int(self._db.query(
            "SELECT COUNT(*) AS c FROM output_feed_angles")[0]["c"])

    def purge_all(self) -> int:
        """Delete every published angle — the feed half of a full MLB wipe.
        Returns rows removed."""
        n = self.count()
        self._db.execute("DELETE FROM output_feed_angles")
        return n
