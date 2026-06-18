"""Batch learning extraction: analyze settled outcomes and derive structured
learnings the niches read as soft priors next time.

This is the *algorithm*, deliberately separated from storage. It reads settled
markets + their predictions through the shared :class:`store.db.Database` and
writes the verdicts through a learnings repository — it never owns a connection
or a schema. Two families of learning are produced, both grounded in realized
outcomes (never vibes):

1. ``player_strength`` / ``team_strength`` — per subject, the realized win rate
   vs the average market-implied probability. A large positive gap is a
   "market underprices this subject" signal.
2. ``model_calibration`` — per tournament/series, the average signed error of
   our model probability vs realized outcome (do we systematically over- or
   under-price that context).

Note this is the BATCH complement to the online per-subject residual learning in
:class:`store.subject_ratings.SubjectRatingStore`; the two are intentionally kept
distinct (batch context-priors vs online per-team nudges) so they don't
double-count.
"""

from __future__ import annotations

import json


class LearningExtractor:
    """Derives and stores learnings from settled outcomes.

    ``db`` is the shared :class:`store.db.Database` (read side); ``learnings`` is
    a learnings repository exposing ``add_learning(...)`` (write side)."""

    def __init__(self, db, learnings) -> None:
        self._db = db
        self._learnings = learnings

    def extract_and_store(self, niche: str, min_sample: int = 5,
                          min_confidence: float = 0.65) -> int:
        """Analyze settled outcomes and store structured learnings. Run after
        settlements. Returns the count of learnings stored/updated this pass."""
        stored = 0
        stored += self._learn_subject_strength(niche, min_sample, min_confidence)
        stored += self._learn_model_bias(niche, min_sample, min_confidence)
        return stored

    def _settled_with_predictions(self, niche: str) -> list[dict]:
        """Settled markets joined to their (latest) prediction — the raw input
        for learning extraction."""
        rows = self._db.query(
            "SELECT d.market_id, d.metadata_json, d.outcome_yes, "
            "d.series_ticker, "
            "(SELECT model_prob FROM market_predictions mp "
            " WHERE mp.market_id=d.market_id ORDER BY mp.id DESC LIMIT 1) "
            "  AS model_prob, "
            "(SELECT implied_prob FROM market_predictions mp "
            " WHERE mp.market_id=d.market_id ORDER BY mp.id DESC LIMIT 1) "
            "  AS implied_prob "
            "FROM discovered_markets d WHERE d.niche=? AND d.settled=1", (niche,))
        out = []
        for r in rows:
            try:
                meta = json.loads(r["metadata_json"] or "{}")
            except (json.JSONDecodeError, ValueError):
                meta = {}
            out.append({
                "market_id": r["market_id"],
                "metadata": meta,
                "outcome_yes": bool(r["outcome_yes"]),
                "series_ticker": r["series_ticker"] or "",
                "model_prob": r["model_prob"],
                "implied_prob": r["implied_prob"],
            })
        return out

    def _learn_subject_strength(self, niche: str, min_sample: int,
                                min_confidence: float) -> int:
        settled = self._settled_with_predictions(niche)
        buckets: dict[str, list[dict]] = {}
        for s in settled:
            subj = self._learning_subject_key(niche, s["metadata"])
            if not subj:
                continue
            buckets.setdefault(str(subj), []).append(s)

        stored = 0
        learning_type = "player_strength" if niche == "chess" else "team_strength"
        for subject, rows in buckets.items():
            if len(rows) < min_sample:
                continue
            wins = sum(1 for r in rows if r["outcome_yes"])
            win_rate = wins / len(rows)
            implieds = [r["implied_prob"] for r in rows
                        if r["implied_prob"] is not None]
            avg_implied = sum(implieds) / len(implieds) if implieds else None
            delta = (win_rate - avg_implied) if avg_implied is not None else 0.0
            confidence = min(0.95, 0.5 + 0.05 * len(rows))
            if confidence < min_confidence:
                continue
            self._learnings.add_learning(
                niche, learning_type, subject,
                key="market_underprices" if delta > 0 else "market_overprices",
                value={
                    "avg_true_win_rate": round(win_rate, 4),
                    "avg_implied": round(avg_implied, 4) if avg_implied is not None else None,
                    "delta": round(delta, 4),
                    "sample": len(rows),
                },
                confidence=round(confidence, 4),
                sample_size=len(rows))
            stored += 1
        return stored

    @staticmethod
    def _learning_subject_key(niche: str, meta: dict) -> str | None:
        """Canonical subject string for batch-learning buckets.

        Chess keys on player_a; MLB keys on the full team name (not the Kalshi
        short code) so batch learnings align with the online per-team ratings."""
        if niche == "chess":
            return meta.get("player_a")
        if niche == "mlb":
            from niches.mlb.labels import learning_subject_key
            return learning_subject_key(meta)
        return meta.get("team_a") or meta.get("subject_team")

    def _learn_model_bias(self, niche: str, min_sample: int,
                          min_confidence: float) -> int:
        settled = self._settled_with_predictions(niche)
        buckets: dict[str, list[dict]] = {}
        for s in settled:
            ctx = s["metadata"].get("tournament") or s["series_ticker"]
            if not ctx or s["model_prob"] is None:
                continue
            buckets.setdefault(str(ctx), []).append(s)

        stored = 0
        for ctx, rows in buckets.items():
            usable = [r for r in rows if r["model_prob"] is not None]
            if len(usable) < min_sample:
                continue
            bias = sum(r["model_prob"] - (1.0 if r["outcome_yes"] else 0.0)
                       for r in usable) / len(usable)
            confidence = min(0.95, 0.5 + 0.05 * len(usable))
            if confidence < min_confidence:
                continue
            self._learnings.add_learning(
                niche, "model_calibration", str(ctx),
                key="favorite_overpriced" if bias > 0 else "favorite_underpriced",
                value={"avg_model_bias": round(bias, 4), "sample": len(usable)},
                confidence=round(confidence, 4),
                sample_size=len(usable))
            stored += 1
        return stored
