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

# The insertable receipt columns (see output_feed.schema.result_row).
RESULT_COLUMNS = (
    "angle_id", "thesis_ledger_id", "game_pk", "date_ct", "player",
    "market_type", "side", "line", "line_label", "projected", "projected_stat",
    "actual", "call_hit", "event_hit", "projection_error", "cleared_by",
    "note", "model_prob", "confidence", "settled_at", "published_at",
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

    # ------------------------------------------------------------ receipts
    def append_result(self, row: dict) -> None:
        """Persist one settled receipt. Idempotent per angle_id (a published
        angle has exactly one immutable result). Requires ``angle_id`` and
        ``published_at``."""
        if not row.get("angle_id") or not row.get("published_at"):
            return
        cols = ", ".join(RESULT_COLUMNS)
        marks = ",".join("?" * len(RESULT_COLUMNS))
        self._db.execute(
            f"INSERT OR IGNORE INTO output_feed_results ({cols}) "
            f"VALUES ({marks})",
            tuple(row.get(c) for c in RESULT_COLUMNS))

    def results_for_game(self, game_pk) -> list[dict]:
        """Every settled receipt for one game, publication order. Pure read."""
        if game_pk is None:
            return []
        rows = self._db.query(
            "SELECT * FROM output_feed_results WHERE game_pk=? "
            "ORDER BY result_id", (int(game_pk),))
        return [dict(r) for r in rows]

    def recent_results(self, limit: int = 150) -> list[dict]:
        """Most recently settled receipts, newest first — the feed's rolling
        'receipts' block. Pure read."""
        rows = self._db.query(
            "SELECT * FROM output_feed_results ORDER BY result_id DESC LIMIT ?",
            (int(max(1, limit)),))
        return [dict(r) for r in rows]

    def result_count(self) -> int:
        return int(self._db.query(
            "SELECT COUNT(*) AS c FROM output_feed_results")[0]["c"])

    def pending_results(self, limit: int = 300) -> list[dict]:
        """Published angles whose ledger row has SETTLED but that have no
        receipt yet — the join that decides what the receipt publisher still
        owes the feed. Carries everything the receipt builder needs (the ledger
        grading fields + the angle's stable id). Idempotent by construction:
        once a receipt row exists the angle drops out. Pure read."""
        rows = self._db.query(
            "SELECT a.angle_id AS angle_id, "
            "       a.thesis_ledger_id AS thesis_ledger_id, "
            "       t.game_pk, t.date_ct, t.player, t.market_type, t.side, "
            "       t.line, t.threshold_mode, t.model_prob, t.confidence, "
            "       t.expected_value, t.expected_stat, t.outcome, "
            "       t.actual_value, t.settled_at "
            "FROM output_feed_angles a "
            "JOIN mlb_thesis_ledger t ON t.id = a.thesis_ledger_id "
            "LEFT JOIN output_feed_results r ON r.angle_id = a.angle_id "
            "WHERE t.outcome IS NOT NULL AND r.result_id IS NULL "
            "ORDER BY t.settled_at, a.angle_id LIMIT ?",
            (int(max(1, limit)),))
        return [dict(r) for r in rows]

    def angles_needing_clv(self, date_ct: str) -> list[dict]:
        """Published angles for one CT date whose ledger row settled but has no
        closing-line grade yet — what the once-daily CLV grader still owes.
        Carries the game identity (teams + first pitch, for the Odds-API event
        match) and the grading inputs (side, line, publish-time market_prob).
        Idempotent by construction: a graded row drops out. Pure read."""
        if not date_ct:
            return []
        rows = self._db.query(
            "SELECT a.angle_id, a.thesis_ledger_id, a.game_pk, a.home_team, "
            "       a.away_team, a.first_pitch, a.player, a.market_type, "
            "       a.side, a.line, t.threshold_mode, t.market_prob, "
            "       t.model_prob "
            "FROM output_feed_angles a "
            "JOIN mlb_thesis_ledger t ON t.id = a.thesis_ledger_id "
            "WHERE a.date_ct=? AND t.outcome IS NOT NULL "
            "AND t.closing_market_prob IS NULL ORDER BY a.game_pk, a.angle_id",
            (str(date_ct),))
        return [dict(r) for r in rows]

    def purge_all(self) -> int:
        """Delete every published angle and receipt — the feed half of a full
        MLB wipe. Returns angle rows removed."""
        n = self.count()
        self._db.execute("DELETE FROM output_feed_angles")
        self._db.execute("DELETE FROM output_feed_results")
        return n
