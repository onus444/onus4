"""CS2 total-maps QuantModel (Sprint 7, new).

Over/under on maps played (e.g. "over 2.5 maps in the NaVi vs G2 match") needs a
map-count distribution model the system doesn't have yet — a BO3 sweep vs a
decider is a different question from who wins. Rather than mis-pricing it with
the match-winner Elo, this model is an honest uninformed prior at low
confidence: it tracks the market but never claims an edge, and its declared
required feature (``map_distribution_model``) is absent, so the confidence
breakdown shows exactly why it's weak.
"""

from __future__ import annotations

import time

from engine.confidence import compute_confidence
from engine.prediction import Prediction
from niches.base import QuantModel
from niches.cs2.config import Cs2Config

MODEL_NAME = "cs2_total_maps_v1"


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
        return ["map_distribution_model"]

    @property
    def optional_features(self) -> list[str]:
        return []

    def predict(self, market, metadata, context) -> Prediction:
        mid = getattr(market, "mid", None)
        prob = mid if mid is not None else 0.5
        memory = context.get("memory")
        brier, n = (memory.get_model_calibration(
            "cs2", self.model_name, self.market_type) if memory else (None, 0))
        comps = compute_confidence(
            # We don't have the distribution model the type needs — declared
            # absent so confidence stays honestly low.
            required_features_present={"map_distribution_model": False},
            historical_brier=brier, settled_sample_size=n)
        return Prediction(
            niche="cs2", market_id=market.market_id, venue=market.venue,
            quant_prob=prob, model_name=self.model_name,
            confidence=comps.overall, confidence_components=comps.as_dict(),
            features={
                "market_type": self.market_type,
                "threshold": metadata.get("threshold"),
                "direction": metadata.get("direction"),
                "market_mid": mid,
                "note": "no map-count distribution model yet — implied prior",
            },
            rationale=("total-maps market: no map-count distribution model yet "
                       "— market implied probability used as prior, no edge "
                       "claimed"),
            data_as_of=time.time())
