"""CS2 map-winner QuantModel (Sprint 9, S4: decline-to-differentiate).

Map-level granularity has no model in the system: the only registered CS2 quant
is the match-level Elo, which returns ~0.50 for every map market because it
prices a single map off the same team ratings. The auditor flagged that this
burns AI budget and produces zero predictive value on the entire CS2 map
workload.

Until a real per-map model exists (HLTV / PandaScore per-map win-rate data),
this model EXPLICITLY DECLINES map-level markets: it returns a prediction with
``decline_reason`` set and ``ai_should_skip=True``. The AI orchestrator passes
declined predictions through untouched (no LLM call), and the edge engine
refuses them with ``declined_map_market_no_model`` instead of the misleading
``no_quotes``.

When a per-map model is later built, registering it under ``market_type=
"map_winner"`` automatically routes these markets to it — no other change. SRP
intact.
"""

from __future__ import annotations

import time

from engine.prediction import Prediction
from niches.base import QuantModel
from niches.cs2.config import Cs2Config

MODEL_NAME = "cs2_market_prior_v1_decline_map"
DECLINE_REASON = "map_market_no_model"


class Cs2MapWinnerModel(QuantModel):
    def __init__(self, config) -> None:
        self.config = config
        self.cs_cfg = Cs2Config()

    @property
    def model_name(self) -> str:
        return MODEL_NAME

    @property
    def market_type(self) -> str:
        return "map_winner"

    @property
    def required_features(self) -> list[str]:
        return ["per_map_model"]

    @property
    def optional_features(self) -> list[str]:
        return []

    def predict(self, market, metadata, context) -> Prediction:
        """Decline: no per-map model is registered, so the match-level Elo has
        no signal at map granularity. Returns a 0.0-confidence, AI-skip,
        edge-refused prediction so the market exits the pipeline cleanly."""
        return Prediction(
            niche="cs2",
            market_id=market.market_id,
            venue=getattr(market, "venue", ""),
            quant_prob=0.50,
            model_name=MODEL_NAME,
            confidence=0.0,
            confidence_components={
                "feature_completeness": 0.0,
                "calibration": 0.0,
                "sample_size_factor": 0.0,
                "overall": 0.0,
                "notes": [
                    "declined: map-level market, no per-map model registered"
                ],
            },
            features={
                "market_type": self.market_type,
                "map_number": (metadata or {}).get("map_number"),
                "note": "declined — no per-map model; match-level Elo has no "
                        "map-level signal",
            },
            rationale=("declined: CS2 map-level market has no per-map model "
                       "(match-level Elo carries no map-granularity signal) — "
                       "no edge claimed, AI skipped"),
            decline_reason=DECLINE_REASON,
            ai_should_skip=True,
            data_as_of=time.time(),
        )
