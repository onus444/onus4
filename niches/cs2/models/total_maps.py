"""CS2 total-maps QuantModel (Sprint 7; S3 base-rate fix).

Over/under on maps played (e.g. "over 2.5 maps in the NaVi vs G2 match"). The
original model used the market's own implied probability as an uninformed prior
— a flat 0.50 when no mid was available. The auditor flagged that pro CS2 has a
real *structural* prior here: a Bo3 series goes to a deciding third map only
~43-46% of the time (sweeps are modestly more common than 2-1 results), and the
AI was re-deriving that base rate by hand on every total-maps market.

This model now OWNS that structural prior:

  * The Bo3 deciding-map base rate (P(3 maps played) ≈ 0.44) is the starting
    point for the standard "over 2.5 maps" market.
  * When team ratings are available, a larger rating gap → the stronger team is
    more likely to sweep → lower P(over). Adjusted down by up to 0.08.

The AI on top can still refine on roster/form, but it's no longer fighting a
flat 0.50 baseline.
"""

from __future__ import annotations

import time

from engine.confidence import compute_confidence
from engine.prediction import Prediction
from niches.base import QuantModel
from niches.cs2 import model as cs2_model
from niches.cs2.config import Cs2Config
from niches.cs2.features import resolve_teams

MODEL_NAME = "cs2_total_maps_v1"

# Empirical base rate from pro CS2 historical data: a Bo3 series reaches a
# third (deciding) map ~44% of the time; ~56% end 2-0.
BO3_DECIDING_MAP_BASE_RATE = 0.44
# A "standard" Bo3 total-maps market is over/under 2.5 maps.
_BO3_THRESHOLD = 2.5
# Largest downward shift to P(over) for a lopsided matchup (gap ≥ ~200 Elo).
_MAX_GAP_ADJUSTMENT = 0.08
_GAP_DIVISOR = 2500.0


class Cs2TotalMapsModel(QuantModel):
    def __init__(self, config) -> None:
        self.config = config
        self.cs_cfg = Cs2Config()

    @property
    def model_name(self) -> str:
        return MODEL_NAME

    @property
    def market_type(self) -> str:
        return "total_maps"

    @property
    def required_features(self) -> list[str]:
        return ["bo3_base_rate"]

    @property
    def optional_features(self) -> list[str]:
        return ["team_rating_gap"]

    def predict(self, market, metadata, context) -> Prediction:
        metadata = metadata or {}
        threshold = self._parse_threshold(market, metadata)
        direction = str(metadata.get("direction") or "over").lower()

        # Non-standard thresholds have no empirical prior here → keep the honest
        # market-implied prior (old behavior), no edge claimed.
        if threshold is None or abs(threshold - _BO3_THRESHOLD) > 1e-6:
            return self._market_prior(
                market, metadata,
                f"unsupported total_maps threshold {threshold!r} — only Bo3 "
                f"over/under {_BO3_THRESHOLD} has an empirical base rate")

        prob_over = BO3_DECIDING_MAP_BASE_RATE
        gap, rating_a, rating_b = self._rating_gap(market, metadata, context)
        notes = [f"empirical Bo3 deciding-map base rate "
                 f"{BO3_DECIDING_MAP_BASE_RATE} applied"]
        if gap is not None:
            gap_adjustment = min(_MAX_GAP_ADJUSTMENT, gap / _GAP_DIVISOR)
            prob_over -= gap_adjustment
            notes.append(f"rating gap {gap:.0f} → P(over) −{gap_adjustment:.3f} "
                         f"(stronger team more likely to sweep)")

        # The market asks YES on the stated direction; YES on "over" is
        # P(deciding map), YES on "under" is its complement.
        prob_yes = prob_over if direction != "under" else 1.0 - prob_over

        memory = context.get("memory")
        brier, n = (memory.get_model_calibration(
            "cs2", self.model_name, self.market_type) if memory else (None, 0))
        comps = compute_confidence(
            required_features_present={"bo3_base_rate": True},
            optional_features_present={"team_rating_gap": gap is not None},
            historical_brier=brier, settled_sample_size=n)

        return Prediction(
            niche="cs2", market_id=market.market_id, venue=market.venue,
            quant_prob=prob_yes, model_name=self.model_name,
            confidence=comps.overall, confidence_components=comps.as_dict(),
            features={
                "market_type": self.market_type,
                "threshold": threshold,
                "direction": direction,
                "base_rate_over": BO3_DECIDING_MAP_BASE_RATE,
                "prob_over": round(prob_over, 4),
                "rating_a": rating_a,
                "rating_b": rating_b,
                "rating_gap": round(gap, 1) if gap is not None else None,
                "notes": notes,
            },
            rationale=("total-maps: Bo3 deciding-map base rate "
                       f"{BO3_DECIDING_MAP_BASE_RATE:.2f}"
                       + (f", rating gap {gap:.0f}" if gap is not None else "")
                       + f" → P(over {threshold})={prob_over:.3f}, "
                       f"P(YES {direction})={prob_yes:.3f}"),
            data_as_of=time.time())

    # ----------------------------------------------------------- internals
    def _parse_threshold(self, market, metadata) -> float | None:
        raw = metadata.get("threshold")
        if raw is None:
            raw = getattr(market, "threshold", None)
        try:
            return float(raw) if raw is not None else None
        except (TypeError, ValueError):
            return None

    def _rating_gap(self, market, metadata, context):
        """(abs_gap, rating_a, rating_b) from the Elo fit, or (None, None, None)
        when either team can't be rated."""
        matches = (context or {}).get("matches") or []
        teams = resolve_teams(getattr(market, "title", "") or "", metadata,
                              self.cs_cfg)
        if teams is None or not matches:
            return None, None, None
        team_a, team_b = teams
        ratings = cs2_model.fit_elo(matches, self.cs_cfg)
        rating_a = ratings.get(team_a)
        rating_b = ratings.get(team_b)
        if rating_a is None or rating_b is None:
            return None, rating_a, rating_b
        return abs(rating_a - rating_b), round(rating_a, 1), round(rating_b, 1)

    def _market_prior(self, market, metadata, reason: str) -> Prediction:
        mid = getattr(market, "mid", None)
        prob = mid if mid is not None else 0.5
        return Prediction(
            niche="cs2", market_id=market.market_id, venue=market.venue,
            quant_prob=prob, model_name=self.model_name, confidence=0.05,
            confidence_components={
                "feature_completeness": 0.0, "calibration": 0.5,
                "sample_size_factor": 0.0, "overall": 0.05,
                "notes": [reason],
            },
            features={"market_type": self.market_type,
                      "threshold": metadata.get("threshold"),
                      "direction": metadata.get("direction"),
                      "market_mid": mid, "note": reason},
            rationale=f"total-maps market: {reason} — market-implied prior used",
            data_as_of=time.time())
