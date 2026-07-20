"""Delivered MLB prop theses + their settled outcomes — the durable store behind
thesis-type self-learning.

One bounded context: every venue-agnostic thesis the system delivers is recorded
once (``record``); after its game finals a settlement pass stamps the real
outcome (``settle``); and the generator reads back how a thesis TYPE has fared
(``type_reliability`` / ``type_winrates``) to temper its conviction.

The repo holds NO baseball logic and NO win/loss evaluation (that's
``niches/mlb/thesis_outcomes.py``) — just SQL. Callers pass already-decided
values so the store stays niche-agnostic.
"""

from __future__ import annotations

import json
from typing import Optional

from store.db import now_iso


class ThesisRepo:
    """Sport-parameterized: the default tables are MLB's; a second sport passes
    its own (``wnba_thesis_ledger`` / ``wnba_angle_rejections``) and gets the
    identical ledger machinery — record, settle, ROI/calibration/CLV reads —
    over its own isolated track record."""

    def __init__(self, db, table: str = "mlb_thesis_ledger",
                 rejections_table: str = "mlb_angle_rejections") -> None:
        self._db = db
        self._t = table
        self._rej = rejections_table

    # -------------------------------------------------------------- writes
    def record(self, thesis: dict) -> None:
        """Persist one delivered thesis (pending outcome), including the evidence
        that produced the lean. Idempotent per (game_pk, player, market_type) —
        re-delivering the same game's thesis never double-counts. Requires
        ``player``, ``market_type``, ``side``."""
        if not (thesis.get("player") and thesis.get("market_type")
                and thesis.get("side")):
            return
        evidence = thesis.get("evidence")
        evidence_json = json.dumps(evidence, default=str) if evidence else None
        # The full training-feature vector (every signal from every source) — the
        # complete inputs half of a settled inputs->outcome retraining example.
        features = thesis.get("features")
        features_json = json.dumps(features, default=str) if features else None
        self._db.execute(
            f"INSERT OR IGNORE INTO {self._t} "
            "(game_pk, player, player_id, market_type, line, threshold_mode, "
            "side, model_prob, baseline, conviction, date_ct, created_at, "
            "edge, confidence, opposing_pitcher, kalshi_market_id, evidence_json, "
            "features_json, market_prob, edge_vs_market, bet_recommended, "
            "expected_value, expected_stat, model_epoch, grade, pickem_tier) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (thesis.get("game_pk"), thesis.get("player"), thesis.get("player_id"),
             thesis.get("market_type"), thesis.get("line"),
             thesis.get("threshold_mode"), thesis.get("side"),
             thesis.get("model_prob"), thesis.get("baseline"),
             thesis.get("conviction"), thesis.get("date_ct"), now_iso(),
             thesis.get("edge"), thesis.get("confidence"),
             thesis.get("opposing_pitcher"), thesis.get("kalshi_market_id"),
             evidence_json, features_json, thesis.get("market_prob"),
             thesis.get("edge_vs_market"),
             1 if thesis.get("bet_recommended") else None,
             # The projection the card displayed ('expects 5.3 TB') — the other
             # half of the accuracy receipt once actual_value settles.
             thesis.get("expected_value"), thesis.get("expected_stat"),
             thesis.get("model_epoch"),
             # Conviction stamps so the track-record aggregates can bucket
             # settled outcomes by grade / pick'em tier.
             thesis.get("grade"), thesis.get("pickem_tier")))

    def record_rejection(self, angle: dict, reason: str,
                         date_ct: Optional[str] = None) -> None:
        """Persist one gate-suppressed angle with its disqualifying reason.
        Idempotent per (game_pk, player, market_type, reason) — a re-attempted
        game never double-counts. Requires ``reason``; identity fields are
        best-effort (a malformed card still leaves a trace)."""
        if not reason:
            return
        self._db.execute(
            f"INSERT OR IGNORE INTO {self._rej} "
            "(game_pk, player, player_id, market_type, side, reason, date_ct, "
            "created_at) VALUES (?,?,?,?,?,?,?,?)",
            (angle.get("game_pk"), angle.get("player"), angle.get("player_id"),
             angle.get("market_type"), angle.get("side"), str(reason),
             date_ct, now_iso()))

    def rejection_counts(self) -> dict:
        """``{"total", "by_reason"}`` over every gate-suppressed angle — the
        "N angles suppressed for data-integrity" number the public track record
        cites. Pure read."""
        rows = self._db.query(
            f"SELECT reason, COUNT(*) AS n FROM {self._rej} "
            "GROUP BY reason ORDER BY n DESC")
        by_reason = {str(r["reason"]): int(r["n"]) for r in rows}
        return {"total": sum(by_reason.values()), "by_reason": by_reason}

    def settle(self, thesis_id: int, outcome_won: bool,
               actual_value: Optional[float]) -> None:
        """Stamp a thesis's real outcome (1 = the lean was right). No-op if already
        settled (only rows with NULL outcome are touched)."""
        self._db.execute(
            f"UPDATE {self._t} SET outcome=?, actual_value=?, settled_at=? "
            "WHERE id=? AND outcome IS NULL",
            (1 if outcome_won else 0, actual_value, now_iso(), int(thesis_id)))

    # --------------------------------------------------------------- reads
    def ledger_id(self, game_pk, player: str,
                  market_type: str) -> Optional[int]:
        """The ledger row id for one recorded angle (its natural identity), or
        None — the reference the published output_feed row carries so a public
        angle links back to its full evidence + eventual settled outcome."""
        if game_pk is None or not (player and market_type):
            return None
        rows = self._db.query(
            f"SELECT id FROM {self._t} WHERE game_pk=? AND player=? "
            "AND market_type=? LIMIT 1", (int(game_pk), player, market_type))
        return int(rows[0]["id"]) if rows else None

    def pending_game_pks(self, limit: int = 200) -> list[int]:
        """Distinct game_pks that still have unsettled theses — the caller decides
        which of those games are final before settling them."""
        rows = self._db.query(
            f"SELECT DISTINCT game_pk FROM {self._t} "
            "WHERE outcome IS NULL AND game_pk IS NOT NULL LIMIT ?",
            (int(max(1, limit)),))
        return [int(r["game_pk"]) for r in rows]

    def pending_for_game(self, game_pk: int) -> list[dict]:
        """Unsettled theses for one game (ready to settle once it's final)."""
        if game_pk is None:
            return []
        rows = self._db.query(
            f"SELECT * FROM {self._t} WHERE game_pk=? AND outcome IS NULL",
            (int(game_pk),))
        return [dict(r) for r in rows]

    def count(self) -> int:
        """Total player lines ever scored into this sport's ledger (settled or
        not) — one row per (player, game, market) the model evaluated. The
        cumulative 'player performances' tally. Pure read."""
        return int(self._db.query(
            f"SELECT COUNT(*) AS c FROM {self._t}")[0]["c"])

    def distinct_games(self) -> int:
        """Distinct games this sport has ever analyzed (distinct game_pk over
        the ledger). Pure read."""
        return int(self._db.query(
            f"SELECT COUNT(DISTINCT game_pk) AS c FROM {self._t}")[0]["c"])

    def type_reliability(self, market_type: str, side: str) -> dict:
        """``{games, wins, win_rate}`` for a (market_type, side) bucket over
        settled theses. ``win_rate`` is None until the bucket has any games — the
        generator treats an unproven type as neutral."""
        rows = self._db.query(
            "SELECT COUNT(*) AS games, COALESCE(SUM(outcome),0) AS wins "
            f"FROM {self._t} WHERE market_type=? AND side=? "
            "AND outcome IS NOT NULL", (market_type, side))
        games = int(rows[0]["games"]) if rows else 0
        wins = int(rows[0]["wins"]) if rows else 0
        return {"games": games, "wins": wins,
                "win_rate": (wins / games) if games else None}


    @staticmethod
    def _epoch_clause(epoch) -> tuple[str, tuple]:
        """The optional epoch filter every learning read accepts: rows from ONE
        model epoch only (NULL rows count as epoch 1 — the pre-tagging era).
        ``epoch=None`` (the default, MLB's call shape) reads everything."""
        if epoch is None:
            return "", ()
        return " AND COALESCE(model_epoch, 1) = ?", (int(epoch),)

    def type_winrates(self, min_games: int = 1, epoch=None) -> list[dict]:
        """Per-(market_type, side) settled win-rates, most-played first — for the
        auditor and the dashboard 'which angles actually win' panel."""
        eq, ep = self._epoch_clause(epoch)
        rows = self._db.query(
            "SELECT market_type, side, COUNT(*) AS games, "
            f"COALESCE(SUM(outcome),0) AS wins FROM {self._t} "
            f"WHERE outcome IS NOT NULL{eq} GROUP BY market_type, side "
            "HAVING games >= ? ORDER BY games DESC",
            (*ep, int(max(1, min_games))))
        out = []
        for r in rows:
            games = int(r["games"])
            wins = int(r["wins"])
            out.append({"market_type": r["market_type"], "side": r["side"],
                        "games": games, "wins": wins,
                        "win_rate": wins / games if games else None})
        return out

    def type_roi(self, min_bets: int = 1, epoch=None) -> list[dict]:
        """Per-(market_type, side) realized ROI over settled angles that carried a
        market price — the money scoreboard. ROI is the average per-unit return at
        the consensus fair price: a win returns ``1/market_prob - 1``, a loss
        ``-1``. This is what makes a low-win-rate longshot read as the +EV bet it
        is. ``bets`` counts only priced+settled rows; ``win_rate`` rides along for
        context. Pure read + arithmetic (no model logic)."""
        eq, ep = self._epoch_clause(epoch)
        rows = self._db.query(
            "SELECT market_type, side, outcome, market_prob, bet_recommended "
            f"FROM {self._t} WHERE outcome IS NOT NULL "
            f"AND market_prob IS NOT NULL AND market_prob > 0{eq}", ep)
        buckets: dict[tuple, dict] = {}
        for r in rows:
            key = (r["market_type"], r["side"])
            b = buckets.setdefault(key, {"bets": 0, "wins": 0, "ret": 0.0,
                                         "recommended": 0})
            won = int(r["outcome"]) == 1
            b["bets"] += 1
            b["wins"] += 1 if won else 0
            b["recommended"] += 1 if r["bet_recommended"] else 0
            b["ret"] += (1.0 / float(r["market_prob"]) - 1.0) if won else -1.0
        out = []
        for (mtype, side), b in buckets.items():
            if b["bets"] < min_bets:
                continue
            out.append({
                "market_type": mtype, "side": side, "bets": b["bets"],
                "wins": b["wins"], "recommended": b["recommended"],
                "win_rate": b["wins"] / b["bets"],
                "roi": round(b["ret"] / b["bets"], 4),
            })
        out.sort(key=lambda d: d["bets"], reverse=True)
        return out

    def roi_reliability(self, market_type: str, side: str) -> dict:
        """``{bets, roi}`` for one (market_type, side) bucket — the conviction
        tilt's money signal. ``roi`` is None until the bucket has settled angles
        that carried a market price, so the generator leaves an unproven (or
        un-priced) type neutral instead of fading a longshot for its low win
        rate."""
        rows = self._db.query(
            f"SELECT outcome, market_prob FROM {self._t} "
            "WHERE market_type=? AND side=? AND outcome IS NOT NULL "
            "AND market_prob IS NOT NULL AND market_prob > 0",
            (market_type, side))
        if not rows:
            return {"bets": 0, "roi": None}
        ret = sum((1.0 / float(r["market_prob"]) - 1.0)
                  if int(r["outcome"]) == 1 else -1.0 for r in rows)
        return {"bets": len(rows), "roi": round(ret / len(rows), 4)}

    def record_clv(self, thesis_id: int, closing_market_prob,
                   clv) -> None:
        """Stamp a row's closing-line grade. Only fills empty grades (a closing
        line is a fact — never re-graded)."""
        self._db.execute(
            f"UPDATE {self._t} SET closing_market_prob=?, clv=? "
            "WHERE id=? AND closing_market_prob IS NULL",
            (closing_market_prob, clv, int(thesis_id)))

    def side_clv(self, min_bets: int = 1, epoch=None) -> list[dict]:
        """Per-(market_type, side) closing-line value over graded angles — the
        side-resolution twin of ``type_clv``, feeding the market-shrink trust
        weight (an over side and an under side can have opposite sharpness, as
        the strikeout ledger proved). Pure read + arithmetic."""
        eq, ep = self._epoch_clause(epoch)
        rows = self._db.query(
            f"SELECT market_type, side, clv FROM {self._t} "
            f"WHERE clv IS NOT NULL{eq}", ep)
        buckets: dict[tuple, list[float]] = {}
        for r in rows:
            buckets.setdefault((r["market_type"], r["side"]),
                               []).append(float(r["clv"]))
        out = []
        for (mtype, side), vals in buckets.items():
            if len(vals) < min_bets:
                continue
            out.append({
                "market_type": mtype, "side": side, "bets": len(vals),
                "avg_clv": round(sum(vals) / len(vals), 4),
                "beat_close_rate": round(
                    sum(1 for v in vals if v > 0) / len(vals), 3),
            })
        out.sort(key=lambda d: d["bets"], reverse=True)
        return out

    def type_clv(self, min_bets: int = 1, epoch=None) -> list[dict]:
        """Per-market_type closing-line value over graded angles: ``avg_clv``
        (positive = our calls beat the close on average — the sharpest quality
        signal) and ``beat_close_rate``. Pure read + arithmetic."""
        eq, ep = self._epoch_clause(epoch)
        rows = self._db.query(
            f"SELECT market_type, clv FROM {self._t} "
            f"WHERE clv IS NOT NULL{eq}", ep)
        buckets: dict[str, list[float]] = {}
        for r in rows:
            buckets.setdefault(r["market_type"], []).append(float(r["clv"]))
        out = []
        for mtype, vals in buckets.items():
            if len(vals) < min_bets:
                continue
            out.append({
                "market_type": mtype, "bets": len(vals),
                "avg_clv": round(sum(vals) / len(vals), 4),
                "beat_close_rate": round(
                    sum(1 for v in vals if v > 0) / len(vals), 3),
            })
        out.sort(key=lambda d: d["bets"], reverse=True)
        return out

    def confidence_hit_rates(self, min_games: int = 1, epoch=None) -> list[dict]:
        """Historical call hit-rate bucketed by CONFIDENCE tier over settled
        angles — the 'do the confident calls actually hit more' trust stat. The
        tier cutpoints mirror ``output_feed.schema.confidence_tier`` (high >=
        0.70, medium >= 0.45, else low). Ordered high → low. Pure read."""
        rows = self._db.query(
            "SELECT CASE WHEN confidence >= 0.70 THEN 'high' "
            "            WHEN confidence >= 0.45 THEN 'medium' "
            "            ELSE 'low' END AS tier, "
            "       COUNT(*) AS games, COALESCE(SUM(outcome),0) AS wins "
            f"FROM {self._t} "
            "WHERE outcome IS NOT NULL AND confidence IS NOT NULL"
            f"{self._epoch_clause(epoch)[0]} GROUP BY tier",
            self._epoch_clause(epoch)[1])
        order = {"high": 0, "medium": 1, "low": 2}
        out = []
        for r in rows:
            games = int(r["games"])
            if games < min_games:
                continue
            wins = int(r["wins"])
            out.append({"tier": r["tier"], "games": games, "wins": wins,
                        "hit_rate": round(wins / games, 3) if games else None})
        out.sort(key=lambda d: order.get(d["tier"], 9))
        return out

    def grade_hit_rates(self, min_games: int = 1, epoch=None) -> list[dict]:
        """Settled call hit-rate bucketed by GRADE (prime / solid / pass) — so
        a recap can lead with 'our PRIME calls hit X%' instead of a flat all-
        angles number. Ordered prime → solid → pass. Pure read."""
        return self._conviction_hit_rates(
            "grade", {"prime": 0, "solid": 1, "pass": 2}, min_games, epoch)

    def pickem_hit_rates(self, min_games: int = 1, epoch=None) -> list[dict]:
        """Settled call hit-rate bucketed by PICK'EM tier (top / good / thin /
        skip) — the fixed-multiplier-app conviction segmentation. Ordered top →
        skip. Pure read."""
        return self._conviction_hit_rates(
            "pickem_tier", {"top": 0, "good": 1, "thin": 2, "skip": 3},
            min_games, epoch)

    def _conviction_hit_rates(self, column: str, order: dict,
                              min_games: int, epoch) -> list[dict]:
        """Shared hit-rate-by-conviction-bucket read (grade / pickem_tier). The
        column is a fixed identifier (never user input). Rows with a NULL bucket
        are excluded (an angle that carried no such stamp)."""
        eq, ep = self._epoch_clause(epoch)
        rows = self._db.query(
            f"SELECT {column} AS tier, COUNT(*) AS games, "
            f"COALESCE(SUM(outcome),0) AS wins FROM {self._t} "
            f"WHERE outcome IS NOT NULL AND {column} IS NOT NULL{eq} "
            f"GROUP BY {column}", ep)
        out = []
        for r in rows:
            games = int(r["games"])
            if games < min_games:
                continue
            wins = int(r["wins"])
            out.append({"tier": r["tier"], "games": games, "wins": wins,
                        "hit_rate": round(wins / games, 3) if games else None})
        out.sort(key=lambda d: order.get(d["tier"], 9))
        return out

    def type_projection_accuracy(self, min_games: int = 1, epoch=None) -> list[dict]:
        """Per-market_type POINT-ESTIMATE accuracy over settled angles that
        carried a projection: mean signed error (``bias`` — positive means the
        projections run HIGH) and mean absolute error (``mae`` — how far off a
        typical projection lands). The receipts' aggregate ('TB projections run
        ~1.5 high') and the memory signal a future de-bias reads. Distinct from
        ``type_calibration``, which grades the PROBABILITY, not the projected
        count. Pure read + arithmetic."""
        eq, ep = self._epoch_clause(epoch)
        rows = self._db.query(
            "SELECT market_type, expected_value, actual_value "
            f"FROM {self._t} WHERE outcome IS NOT NULL "
            f"AND expected_value IS NOT NULL AND actual_value IS NOT NULL{eq}",
            ep)
        buckets: dict[str, dict] = {}
        for r in rows:
            b = buckets.setdefault(r["market_type"],
                                   {"n": 0, "err": 0.0, "abs": 0.0})
            err = float(r["expected_value"]) - float(r["actual_value"])
            b["n"] += 1
            b["err"] += err
            b["abs"] += abs(err)
        out = []
        for mtype, b in buckets.items():
            if b["n"] < min_games:
                continue
            out.append({
                "market_type": mtype, "games": b["n"],
                "bias": round(b["err"] / b["n"], 3),
                "mae": round(b["abs"] / b["n"], 3),
            })
        out.sort(key=lambda d: d["games"], reverse=True)
        return out

    def type_calibration(self, min_games: int = 1, epoch=None) -> list[dict]:
        """Per-market_type calibration: the model's average probability of the
        EVENT vs how often the event actually happened (recovered per-row from the
        side). The honest 'is the model's number true' measure — a small gap means
        well-calibrated even when raw win rate looks low. Pure read + arithmetic."""
        eq, ep = self._epoch_clause(epoch)
        rows = self._db.query(
            f"SELECT market_type, side, model_prob, outcome FROM {self._t} "
            f"WHERE outcome IS NOT NULL AND model_prob IS NOT NULL{eq}", ep)
        buckets: dict[str, dict] = {}
        for r in rows:
            b = buckets.setdefault(r["market_type"],
                                   {"n": 0, "pred": 0.0, "real": 0.0})
            event = int(r["outcome"]) if str(r["side"]).upper() == "YES" \
                else 1 - int(r["outcome"])
            b["n"] += 1
            b["pred"] += float(r["model_prob"])
            b["real"] += event
        out = []
        for mtype, b in buckets.items():
            if b["n"] < min_games:
                continue
            pred = b["pred"] / b["n"]
            real = b["real"] / b["n"]
            out.append({
                "market_type": mtype, "games": b["n"],
                "predicted": round(pred, 4), "actual": round(real, 4),
                "gap": round(pred - real, 4),
            })
        out.sort(key=lambda d: d["games"], reverse=True)
        return out

    def settled_sample(self, limit: int = 400, epoch=None) -> list[dict]:
        """Recently settled angles (newest first) with the fields the auditor needs
        to judge angle accuracy + calibration: type, side, line, the model's
        probability, the outcome, and the actual stat. Pure read."""
        eq, ep = self._epoch_clause(epoch)
        rows = self._db.query(
            "SELECT market_type, side, line, threshold_mode, model_prob, "
            f"confidence, outcome, actual_value FROM {self._t} "
            f"WHERE outcome IS NOT NULL{eq} "
            "ORDER BY settled_at DESC, id DESC LIMIT ?",
            (*ep, int(max(1, limit))))
        return [dict(r) for r in rows]

    def settled_training_rows(self, limit: int = 5000) -> list[dict]:
        """Settled angles with their COMPLETE feature vector + label — the rows the
        training export flattens. Identity/label columns plus ``features_json``
        (the full inputs). Newest first. Pure read."""
        rows = self._db.query(
            "SELECT id, game_pk, date_ct, player, market_type, side, line, "
            "threshold_mode, model_prob, confidence, outcome, actual_value, "
            f"features_json FROM {self._t} "
            "WHERE outcome IS NOT NULL ORDER BY settled_at DESC, id DESC LIMIT ?",
            (int(max(1, limit)),))
        return [dict(r) for r in rows]

    def recent_angles(self, limit: int = 400) -> list[dict]:
        """Most-recently recorded angles (settled or not) with their evidence — the
        auditor reads the data-completeness stamp to judge how data-backed the
        angles are. Pure read."""
        rows = self._db.query(
            "SELECT player, player_id, market_type, side, confidence, "
            f"evidence_json, date_ct FROM {self._t} ORDER BY id DESC "
            "LIMIT ?", (int(max(1, limit)),))
        return [dict(r) for r in rows]

    def purge_all(self) -> int:
        """Delete every recorded thesis and gate rejection — the thesis-ledger
        half of a full MLB wipe (both tables are MLB-only, no niche column).
        Returns thesis rows removed."""
        n = self._db.query(
            f"SELECT COUNT(*) AS c FROM {self._t}")[0]["c"]
        self._db.execute(f"DELETE FROM {self._t}")
        self._db.execute(f"DELETE FROM {self._rej}")
        return int(n)


# Back-compat alias — every existing import keeps working.
MLBThesisRepo = ThesisRepo
