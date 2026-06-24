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


class MLBThesisRepo:
    def __init__(self, db) -> None:
        self._db = db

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
            "INSERT OR IGNORE INTO mlb_thesis_ledger "
            "(game_pk, player, player_id, market_type, line, threshold_mode, "
            "side, model_prob, baseline, conviction, date_ct, created_at, "
            "edge, confidence, opposing_pitcher, kalshi_market_id, evidence_json, "
            "features_json) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (thesis.get("game_pk"), thesis.get("player"), thesis.get("player_id"),
             thesis.get("market_type"), thesis.get("line"),
             thesis.get("threshold_mode"), thesis.get("side"),
             thesis.get("model_prob"), thesis.get("baseline"),
             thesis.get("conviction"), thesis.get("date_ct"), now_iso(),
             thesis.get("edge"), thesis.get("confidence"),
             thesis.get("opposing_pitcher"), thesis.get("kalshi_market_id"),
             evidence_json, features_json))

    def settle(self, thesis_id: int, outcome_won: bool,
               actual_value: Optional[float]) -> None:
        """Stamp a thesis's real outcome (1 = the lean was right). No-op if already
        settled (only rows with NULL outcome are touched)."""
        self._db.execute(
            "UPDATE mlb_thesis_ledger SET outcome=?, actual_value=?, settled_at=? "
            "WHERE id=? AND outcome IS NULL",
            (1 if outcome_won else 0, actual_value, now_iso(), int(thesis_id)))

    # --------------------------------------------------------------- reads
    def pending_game_pks(self, limit: int = 200) -> list[int]:
        """Distinct game_pks that still have unsettled theses — the caller decides
        which of those games are final before settling them."""
        rows = self._db.query(
            "SELECT DISTINCT game_pk FROM mlb_thesis_ledger "
            "WHERE outcome IS NULL AND game_pk IS NOT NULL LIMIT ?",
            (int(max(1, limit)),))
        return [int(r["game_pk"]) for r in rows]

    def pending_for_game(self, game_pk: int) -> list[dict]:
        """Unsettled theses for one game (ready to settle once it's final)."""
        if game_pk is None:
            return []
        rows = self._db.query(
            "SELECT * FROM mlb_thesis_ledger WHERE game_pk=? AND outcome IS NULL",
            (int(game_pk),))
        return [dict(r) for r in rows]

    def type_reliability(self, market_type: str, side: str) -> dict:
        """``{games, wins, win_rate}`` for a (market_type, side) bucket over
        settled theses. ``win_rate`` is None until the bucket has any games — the
        generator treats an unproven type as neutral."""
        rows = self._db.query(
            "SELECT COUNT(*) AS games, COALESCE(SUM(outcome),0) AS wins "
            "FROM mlb_thesis_ledger WHERE market_type=? AND side=? "
            "AND outcome IS NOT NULL", (market_type, side))
        games = int(rows[0]["games"]) if rows else 0
        wins = int(rows[0]["wins"]) if rows else 0
        return {"games": games, "wins": wins,
                "win_rate": (wins / games) if games else None}

    def type_winrates(self, min_games: int = 1) -> list[dict]:
        """Per-(market_type, side) settled win-rates, most-played first — for the
        auditor and the dashboard 'which angles actually win' panel."""
        rows = self._db.query(
            "SELECT market_type, side, COUNT(*) AS games, "
            "COALESCE(SUM(outcome),0) AS wins FROM mlb_thesis_ledger "
            "WHERE outcome IS NOT NULL GROUP BY market_type, side "
            "HAVING games >= ? ORDER BY games DESC", (int(max(1, min_games)),))
        out = []
        for r in rows:
            games = int(r["games"])
            wins = int(r["wins"])
            out.append({"market_type": r["market_type"], "side": r["side"],
                        "games": games, "wins": wins,
                        "win_rate": wins / games if games else None})
        return out

    def settled_sample(self, limit: int = 400) -> list[dict]:
        """Recently settled angles (newest first) with the fields the auditor needs
        to judge angle accuracy + calibration: type, side, line, the model's
        probability, the outcome, and the actual stat. Pure read."""
        rows = self._db.query(
            "SELECT market_type, side, line, threshold_mode, model_prob, "
            "confidence, outcome, actual_value FROM mlb_thesis_ledger "
            "WHERE outcome IS NOT NULL ORDER BY settled_at DESC, id DESC LIMIT ?",
            (int(max(1, limit)),))
        return [dict(r) for r in rows]

    def settled_training_rows(self, limit: int = 5000) -> list[dict]:
        """Settled angles with their COMPLETE feature vector + label — the rows the
        training export flattens. Identity/label columns plus ``features_json``
        (the full inputs). Newest first. Pure read."""
        rows = self._db.query(
            "SELECT id, game_pk, date_ct, player, market_type, side, line, "
            "threshold_mode, model_prob, confidence, outcome, actual_value, "
            "features_json FROM mlb_thesis_ledger "
            "WHERE outcome IS NOT NULL ORDER BY settled_at DESC, id DESC LIMIT ?",
            (int(max(1, limit)),))
        return [dict(r) for r in rows]

    def recent_angles(self, limit: int = 400) -> list[dict]:
        """Most-recently recorded angles (settled or not) with their evidence — the
        auditor reads the data-completeness stamp to judge how data-backed the
        angles are. Pure read."""
        rows = self._db.query(
            "SELECT player, player_id, market_type, side, confidence, "
            "evidence_json, date_ct FROM mlb_thesis_ledger ORDER BY id DESC "
            "LIMIT ?", (int(max(1, limit)),))
        return [dict(r) for r in rows]

    def purge_all(self) -> int:
        """Delete every recorded thesis — the thesis-ledger half of a full MLB
        wipe (the table is MLB-only, no niche column). Returns rows removed."""
        n = self._db.query(
            "SELECT COUNT(*) AS c FROM mlb_thesis_ledger")[0]["c"]
        self._db.execute("DELETE FROM mlb_thesis_ledger")
        return int(n)
