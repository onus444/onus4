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

import json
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
    "stage", "pending_json", "caveat",
    "grade", "calibrated_prob", "fair_american", "book_american",
    "ev_pct_offered", "simple_call", "pickem_tier", "pickem_call",
    "sport", "recent_hit_rate", "market_prob",
    # Epoch-2 site surfaces (v1-additive): the curated typed factor object the
    # 'why' chips + expand read (evidence_json), the model epoch that produced
    # the row, and when the angle first firmed (a calibrated price arrived).
    "evidence_json", "model_epoch", "firmed_at",
)

# The subset an in-place maturation (preliminary → final) is allowed to refresh:
# the modeling read may sharpen once the opposing lineup posts, and the ledger
# link is set only when the final angle is graded. Identity (game_pk/player/
# market_type), the stable angle_id, and the original published_at never change —
# a buyer keeps the exact angle they unlocked, now upgraded to the confirmed call.
MATURABLE_COLUMNS = (
    "line", "threshold_mode", "line_label", "headline", "model_prob",
    "confidence", "confidence_tier", "strength", "market_verdict",
    "predictability_tier", "predictability_score", "reasons_json",
    "thesis_ledger_id", "stage", "pending_json", "caveat",
    "grade", "calibrated_prob", "fair_american", "book_american",
    "ev_pct_offered", "simple_call", "pickem_tier", "pickem_call",
    "recent_hit_rate", "market_prob",
    # The modeling read refreshes at maturation; firmed_at is set the moment a
    # preliminary firms (a real price arrives). model_epoch is insert-only.
    "evidence_json", "firmed_at",
)

# The insertable receipt columns (see output_feed.schema.result_row).
RESULT_COLUMNS = (
    "angle_id", "thesis_ledger_id", "game_pk", "date_ct", "player",
    "market_type", "side", "line", "line_label", "projected", "projected_stat",
    "actual", "call_hit", "event_hit", "projection_error", "cleared_by",
    "note", "model_prob", "confidence", "settled_at", "published_at",
    "sport",
    # Conviction + epoch on the settled row so recaps can segment performance
    # by grade / pick'em tier and scope to the current model epoch.
    "grade", "pickem_tier", "model_epoch",
)


def _line_move(side, prelim_event_prob, final_event_prob):
    """The signed market move oriented to OUR side: the market's EVENT (over)
    probability delta, flipped for a NO (under) call — so positive always
    means 'the market moved toward us after we published'. None when either
    read lacked a price."""
    if prelim_event_prob is None or final_event_prob is None:
        return None
    try:
        delta = float(final_event_prob) - float(prelim_event_prob)
    except (TypeError, ValueError):
        return None
    if str(side or "").upper() in ("NO", "UNDER"):
        delta = -delta
    return round(delta, 4)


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

    def append_or_mature(self, row: dict) -> str:
        """Publish an angle earlier and mature it in place. The lifecycle-aware
        upsert behind the preliminary/final publish:

          * no row yet for (game_pk, player, market_type) → INSERT it (a fresh
            preliminary or final angle). Returns ``"inserted"``.
          * an existing PRELIMINARY row and this publish is FINAL → UPDATE the
            maturable columns in place under the SAME ``angle_id`` (a buyer keeps
            the exact angle, now the confirmed call). Returns ``"matured"``.
          * an existing FINAL row → immutable, no-op. Returns ``"final"``.
          * an existing PRELIMINARY row and this publish is also PRELIMINARY →
            no-op (the first preliminary is stable; we don't churn its number each
            scan). Returns ``"preliminary"``.
          * an INVALIDATED row → left as-is (a dead call is never resurrected).
            Returns ``"invalidated"``.

        Requires the same hard fields as ``append``."""
        if not (row.get("player") and row.get("market_type")
                and row.get("side") and row.get("published_at")):
            return "skipped"
        existing = self._by_identity(
            row.get("game_pk"), row.get("player"), row.get("market_type"))
        if existing is None:
            self.append(row)
            return "inserted"
        if existing.get("invalidated"):
            return "invalidated"
        if existing.get("stage") == "final":
            return "final"
        if row.get("stage") != "final":
            return "preliminary"          # preliminary → preliminary: keep stable
        sets = ", ".join(f"{c}=?" for c in MATURABLE_COLUMNS)
        self._db.execute(
            f"UPDATE output_feed_angles SET {sets} WHERE angle_id=?",
            (*(row.get(c) for c in MATURABLE_COLUMNS),
             int(existing["angle_id"])))
        # The line-move signal: how far the market moved between the
        # preliminary publish and this final read, oriented to OUR side
        # (positive = the market came toward the call — pre-game steam, the
        # live cousin of CLV). Only computable when both reads carried a price.
        move = _line_move(existing.get("side"), existing.get("market_prob"),
                          row.get("market_prob"))
        if move is not None:
            self._db.execute(
                "UPDATE output_feed_angles SET line_move=? WHERE angle_id=?",
                (move, int(existing["angle_id"])))
        return "matured"

    def invalidate(self, angle_id: int, reason: str,
                   invalidated_at: str) -> bool:
        """Mark a published angle dead (e.g. its starter was scratched after we
        published) so a buyer is told honestly rather than left holding a call
        that can't come in. Idempotent — only flips an angle that isn't already
        invalidated. Returns whether a row was flipped."""
        current = self.get_angle(int(angle_id))
        if current is None or current.get("invalidated"):
            return False
        self._db.execute(
            "UPDATE output_feed_angles SET invalidated=1, invalidated_reason=?, "
            "invalidated_at=? WHERE angle_id=?",
            (str(reason), str(invalidated_at), int(angle_id)))
        return True

    def _by_identity(self, game_pk, player, market_type):
        """The existing row for a (game_pk, player, market_type) identity, or
        None — the maturation lookup. Matches the UNIQUE key exactly."""
        if not (player and market_type):
            return None
        rows = self._db.query(
            "SELECT * FROM output_feed_angles WHERE "
            "game_pk IS ? AND player=? AND market_type=? LIMIT 1",
            (game_pk if game_pk is None else int(game_pk),
             str(player), str(market_type)))
        return dict(rows[0]) if rows else None

    def angles_for_date(self, date_ct: str, sport: str | None = None
                        ) -> list[dict]:
        """Every published angle for one CT date, publication order. ``sport``
        scopes the read to one sport's rows (the multi-sport feed seam); None —
        the pre-multi-sport call shape — returns every sport's. Pure read."""
        if not date_ct:
            return []
        if sport:
            rows = self._db.query(
                "SELECT * FROM output_feed_angles WHERE date_ct=? AND sport=? "
                "ORDER BY angle_id", (str(date_ct), str(sport)))
        else:
            rows = self._db.query(
                "SELECT * FROM output_feed_angles WHERE date_ct=? "
                "ORDER BY angle_id", (str(date_ct),))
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

    def unfirmed_open_angles(self, sport: str, limit: int = 1000
                             ) -> list[dict]:
        """One sport's still-live, still-UNFIRMED published angles — the
        candidates the firm-up cutoff sweep resolves. 'Live' = not invalidated;
        'unfirmed' = no market line calibrated it (``calibrated_prob`` null AND
        no ``firmed_at``). Carries just the id + first pitch the pure sweep
        needs. Store-driven, so it catches a lingering early read even after its
        game has left the slate. Pure read."""
        rows = self._db.query(
            "SELECT angle_id, first_pitch, game_pk, player, market_type "
            "FROM output_feed_angles "
            "WHERE sport=? AND invalidated=0 "
            "AND calibrated_prob IS NULL AND firmed_at IS NULL "
            "ORDER BY angle_id DESC LIMIT ?",
            (str(sport), int(max(1, limit))))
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

    def results_for_angles(self, angle_ids) -> list[dict]:
        """Settled receipts for a set of specific angle_ids — the join the
        marketing receipts pack uses to post outcomes for exactly the angles it
        posted as picks. Empty for an empty/None set. Pure read."""
        ids = [int(a) for a in (angle_ids or []) if a is not None]
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        rows = self._db.query(
            f"SELECT * FROM output_feed_results WHERE angle_id IN ({marks})",
            tuple(ids))
        return [dict(r) for r in rows]

    def recent_results(self, limit: int = 150, sport: str | None = None
                       ) -> list[dict]:
        """Most recently settled receipts, newest first — the feed's rolling
        'receipts' block. ``sport`` scopes to one sport; None returns all.
        Pure read."""
        if sport:
            rows = self._db.query(
                "SELECT * FROM output_feed_results WHERE sport=? "
                "ORDER BY result_id DESC LIMIT ?",
                (str(sport), int(max(1, limit))))
        else:
            rows = self._db.query(
                "SELECT * FROM output_feed_results "
                "ORDER BY result_id DESC LIMIT ?", (int(max(1, limit)),))
        return [dict(r) for r in rows]

    def result_count(self) -> int:
        return int(self._db.query(
            "SELECT COUNT(*) AS c FROM output_feed_results")[0]["c"])

    def settled_with_evidence(self, sport: str, epoch=None,
                              limit: int = 800) -> list[dict]:
        """One sport's settled receipts, each joined (by ``angle_id``) to the
        published angle's stored evidence factors — the rows the attribution
        learner grades ("when this reason fired, did the call win?"). Newest
        first; ``epoch`` scopes to one model epoch so a rebuilt model never
        learns from a dead model's record. ``evidence`` comes back a parsed
        dict ({} when the angle predates evidence). Pure read."""
        eq, ep = ("", ()) if epoch is None else (" AND r.model_epoch=?",
                                                 (int(epoch),))
        rows = self._db.query(
            "SELECT r.player, r.date_ct, r.market_type, r.side, r.line, "
            "       r.line_label, r.model_prob, r.call_hit, r.note, "
            "       r.projected, r.actual, r.projection_error, r.cleared_by, "
            "       r.grade, r.model_epoch, a.evidence_json "
            "FROM output_feed_results r "
            "JOIN output_feed_angles a ON a.angle_id = r.angle_id "
            f"WHERE r.sport=?{eq} "
            "ORDER BY r.result_id DESC LIMIT ?",
            (str(sport), *ep, int(max(1, limit))))
        out: list[dict] = []
        for r in rows:
            row = dict(r)
            ejson = row.pop("evidence_json", None)
            try:
                row["evidence"] = json.loads(ejson) if ejson else {}
            except (TypeError, ValueError):
                row["evidence"] = {}
            out.append(row)
        return out

    @staticmethod
    def _thesis_table(sport: str) -> str:
        """One sport's graded-ledger table, by the naming convention every
        sport follows. Guarded to an identifier so a sport string can never
        smuggle SQL into the join."""
        sport = str(sport or "mlb")
        if not sport.isidentifier():
            sport = "mlb"
        return f"{sport}_thesis_ledger"

    def pending_results(self, limit: int = 300, sport: str = "mlb"
                        ) -> list[dict]:
        """One sport's published angles whose ledger row has SETTLED but that
        have no receipt yet — the join that decides what the receipt publisher
        still owes the feed. Carries everything the receipt builder needs (the
        ledger grading fields + the angle's stable id). Idempotent by
        construction: once a receipt row exists the angle drops out.

        Grading firmness guard (invariant: a graded angle is never an early
        read): only FIRMED, still-live angles are ever gradeable — the angle
        must carry a market-calibrated price (``calibrated_prob`` set or the
        ``firmed_at`` stamp) and must not be invalidated. An unfirmed early read
        (voided at the firm-up cutoff) therefore never receives a graded result.
        Pure read."""
        rows = self._db.query(
            "SELECT a.angle_id AS angle_id, "
            "       a.thesis_ledger_id AS thesis_ledger_id, "
            "       a.grade, a.pickem_tier, a.model_epoch, "
            "       t.game_pk, t.date_ct, t.player, t.market_type, t.side, "
            "       t.line, t.threshold_mode, t.model_prob, t.confidence, "
            "       t.expected_value, t.expected_stat, t.outcome, "
            "       t.actual_value, t.settled_at "
            "FROM output_feed_angles a "
            f"JOIN {self._thesis_table(sport)} t ON t.id = a.thesis_ledger_id "
            "LEFT JOIN output_feed_results r ON r.angle_id = a.angle_id "
            "WHERE a.sport=? AND t.outcome IS NOT NULL AND r.result_id IS NULL "
            "AND a.invalidated=0 "
            "AND (a.calibrated_prob IS NOT NULL OR a.firmed_at IS NOT NULL) "
            "ORDER BY t.settled_at, a.angle_id LIMIT ?",
            (str(sport), int(max(1, limit))))
        return [dict(r) for r in rows]

    def angles_needing_clv(self, date_ct: str, sport: str = "mlb"
                           ) -> list[dict]:
        """One sport's published angles for one CT date whose ledger row settled
        but has no closing-line grade yet — what the once-daily CLV grader still
        owes. Carries the game identity (teams + first pitch, for the Odds-API
        event match) and the grading inputs (side, line, publish-time
        market_prob). Idempotent by construction: a graded row drops out. Pure
        read."""
        if not date_ct:
            return []
        rows = self._db.query(
            "SELECT a.angle_id, a.thesis_ledger_id, a.game_pk, a.home_team, "
            "       a.away_team, a.first_pitch, a.player, a.market_type, "
            "       a.side, a.line, t.threshold_mode, t.market_prob, "
            "       t.model_prob "
            "FROM output_feed_angles a "
            f"JOIN {self._thesis_table(sport)} t ON t.id = a.thesis_ledger_id "
            "WHERE a.date_ct=? AND a.sport=? AND t.outcome IS NOT NULL "
            "AND t.closing_market_prob IS NULL ORDER BY a.game_pk, a.angle_id",
            (str(date_ct), str(sport)))
        return [dict(r) for r in rows]

    def purge_all(self) -> int:
        """Delete every published angle and receipt — the feed half of a full
        MLB wipe. Returns angle rows removed."""
        n = self.count()
        self._db.execute("DELETE FROM output_feed_angles")
        self._db.execute("DELETE FROM output_feed_results")
        return n
