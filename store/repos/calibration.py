"""Active-learning calibration: per-model rolling Brier and per-subject history,
plus the compact recent-calibration signal the AI orchestrator reads to know
whether it's been helping. This is what wires settled outcomes back into
prediction-time confidence and the AI's reasoning."""

from __future__ import annotations

import json
from typing import Optional

from store.db import now_iso


class CalibrationRepo:
    def __init__(self, db) -> None:
        self._db = db

    def get_recent_calibration(self, niche: str, n: int = 20) -> dict:
        """Recent settled-prediction calibration for a niche — the compact
        signal the AI orchestrator sees so it knows whether it's been helping.
        Returns ``{n, brier, hit_rate, ai_helped, ai_hurt, samples}``."""
        rows = self._db.query(
            "SELECT d.market_id, d.outcome_yes, "
            "(SELECT model_prob FROM market_predictions mp "
            " WHERE mp.market_id=d.market_id ORDER BY mp.id DESC LIMIT 1) "
            "  AS model_prob, "
            "(SELECT ai_adjusted_prob FROM market_predictions mp "
            " WHERE mp.market_id=d.market_id ORDER BY mp.id DESC LIMIT 1) "
            "  AS ai_prob, "
            "(SELECT implied_prob FROM market_predictions mp "
            " WHERE mp.market_id=d.market_id ORDER BY mp.id DESC LIMIT 1) "
            "  AS implied_prob "
            "FROM discovered_markets d WHERE d.niche=? AND d.settled=1 AND "
            "d.outcome_yes IS NOT NULL ORDER BY d.last_seen_at DESC LIMIT ?",
            (niche, int(max(1, n))))
        samples: list[dict] = []
        briers: list[float] = []
        hits = 0
        ai_helped = ai_hurt = 0
        for r in rows:
            outcome = 1.0 if r["outcome_yes"] else 0.0
            final = r["ai_prob"] if r["ai_prob"] is not None else r["model_prob"]
            if final is None:
                continue
            briers.append((final - outcome) ** 2)
            if (final >= 0.5) == bool(r["outcome_yes"]):
                hits += 1
            quant = r["model_prob"]
            if quant is not None and r["ai_prob"] is not None \
                    and abs(r["ai_prob"] - quant) > 1e-9:
                if abs(r["ai_prob"] - outcome) < abs(quant - outcome):
                    ai_helped += 1
                else:
                    ai_hurt += 1
            samples.append({
                "market_id": r["market_id"],
                "model_prob": round(quant, 4) if quant is not None else None,
                "ai_prob": round(r["ai_prob"], 4) if r["ai_prob"] is not None else None,
                "implied": round(r["implied_prob"], 4)
                if r["implied_prob"] is not None else None,
                "outcome": "YES" if r["outcome_yes"] else "NO",
            })
        k = len(briers)
        return {
            "n": k,
            "brier": round(sum(briers) / k, 4) if k else None,
            "hit_rate": round(hits / k, 4) if k else None,
            "ai_helped": ai_helped,
            "ai_hurt": ai_hurt,
            "samples": samples[:10],
        }

    def record_outcome_for_calibration(
        self, market_id: str, niche: str, model_name: str, market_type: str,
        predicted_prob: float | None, ai_adjusted_prob: float | None,
        outcome_yes: bool, subjects: Optional[list] = None,
    ) -> None:
        """Store the data points needed for ``get_model_calibration`` and
        ``get_subject_history``. Keyed by (market_id, model_name) so re-polling a
        settled market is idempotent."""
        self._db.execute(
            "INSERT INTO model_predictions_settled "
            "(market_id, niche, model_name, market_type, subjects_json, "
            "predicted_prob, ai_adjusted_prob, outcome_yes, settled_at) "
            "VALUES (?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(market_id, model_name) DO UPDATE SET "
            "predicted_prob=excluded.predicted_prob, "
            "ai_adjusted_prob=excluded.ai_adjusted_prob, "
            "outcome_yes=excluded.outcome_yes, settled_at=excluded.settled_at, "
            "subjects_json=excluded.subjects_json, market_type=excluded.market_type",
            (market_id, niche, model_name, market_type,
             json.dumps(list(subjects or []), default=str),
             predicted_prob, ai_adjusted_prob, 1 if outcome_yes else 0,
             now_iso()))

    def get_model_calibration(
        self, niche: str, model_name: str, market_type: str,
        window: int = 100,
    ) -> tuple[Optional[float], int]:
        """Return (rolling_brier, sample_size) for the last ``window`` settled
        markets of this exact niche + model + market_type. (None, 0) if no
        samples yet. Brier = mean((predicted_prob − actual_outcome)**2)."""
        rows = self._db.query(
            "SELECT predicted_prob, outcome_yes FROM model_predictions_settled "
            "WHERE niche=? AND model_name=? AND market_type=? AND "
            "predicted_prob IS NOT NULL ORDER BY settled_at DESC LIMIT ?",
            (niche, model_name, market_type, int(max(1, window))))
        if not rows:
            return (None, 0)
        briers = [(float(r["predicted_prob"]) - (1.0 if r["outcome_yes"] else 0.0)) ** 2
                  for r in rows]
        return (sum(briers) / len(briers), len(briers))

    def get_subject_history(
        self, niche: str, subject: str, market_type: Optional[str] = None,
        limit: int = 20,
    ) -> list[dict]:
        """Past settled markets featuring this subject (player/team). Each row:
        {market_id, predicted_prob, outcome_yes, market_type, settled_at}."""
        if not subject:
            return []
        sql = ("SELECT market_id, predicted_prob, outcome_yes, market_type, "
               "settled_at FROM model_predictions_settled "
               "WHERE niche=? AND LOWER(subjects_json) LIKE ?")
        params: list = [niche, f"%{subject.lower()}%"]
        if market_type:
            sql += " AND market_type=?"
            params.append(market_type)
        sql += " ORDER BY settled_at DESC LIMIT ?"
        params.append(int(max(1, limit)))
        out = []
        for r in self._db.query(sql, tuple(params)):
            d = dict(r)
            if d.get("outcome_yes") is not None:
                d["outcome_yes"] = bool(d["outcome_yes"])
            out.append(d)
        return out
