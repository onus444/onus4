"""CS2 match-winner QuantModel (Sprint 7).

The recency- and tier-weighted Elo logic, lifted out of ``Cs2Niche.predict``'s
if/elif into its own object. The pure math stays in ``niches/cs2/model.py``.
"""

from __future__ import annotations

import logging
import time

from config import cfg_get
from engine.confidence import compute_confidence
from engine.prediction import Prediction
from niches.base import QuantModel
from niches.cs2 import model as cs2_model
from niches.cs2.config import Cs2Config
from niches.cs2.features import resolve_teams

log = logging.getLogger(__name__)

MARKET_PRIOR_MODEL = "cs2_market_prior_v1"


class Cs2MatchWinnerModel(QuantModel):
    def __init__(self, config) -> None:
        self.config = config
        self.cs_cfg = Cs2Config()

    @property
    def model_name(self) -> str:
        return cs2_model.MODEL_NAME

    @property
    def market_type(self) -> str:
        return "match_winner"

    @property
    def required_features(self) -> list[str]:
        return ["elo_a", "elo_b", "history_a", "history_b"]

    @property
    def optional_features(self) -> list[str]:
        return ["form_a", "form_b"]

    def predict(self, market, metadata, context) -> Prediction:
        teams = resolve_teams(market.title, metadata, self.cs_cfg)
        matches = context.get("matches") or []
        if teams is None or not matches:
            return self._uninformed(market, "teams unresolved or no match feed")
        team_a, team_b = teams
        result = cs2_model.win_probability(team_a, team_b, matches, self.cs_cfg)
        if result is None:
            return self._uninformed(market, "insufficient match history")
        prob, _legacy_conf, rationale, features = result

        comps = self._confidence(features, context)
        features = {**features, "market_type": self.market_type}
        return Prediction(
            niche="cs2", market_id=market.market_id, venue=market.venue,
            quant_prob=prob, model_name=self.model_name,
            confidence=comps.overall, confidence_components=comps.as_dict(),
            features=features, rationale=rationale, data_as_of=time.time())

    def _confidence(self, features, context):
        memory = context.get("memory")
        min_matches = cfg_get(self.cs_cfg, "min_matches_per_team", 4)
        brier, n = (memory.get_model_calibration(
            "cs2", self.model_name, self.market_type) if memory else (None, 0))
        return compute_confidence(
            required_features_present={
                "elo_a": features.get("elo_a") is not None,
                "elo_b": features.get("elo_b") is not None,
                "history_a": features.get("matches_a", 0) >= min_matches,
                "history_b": features.get("matches_b", 0) >= min_matches,
            },
            optional_features_present={
                "form_a": features.get("form_a") is not None,
                "form_b": features.get("form_b") is not None,
            },
            historical_brier=brier, settled_sample_size=n)

    def _uninformed(self, market, reason: str) -> Prediction:
        mid = getattr(market, "mid", None)
        return Prediction(
            niche="cs2", market_id=market.market_id, venue=market.venue,
            quant_prob=mid if mid is not None else 0.5,
            model_name=MARKET_PRIOR_MODEL, confidence=0.05,
            features={"market_mid": mid, "market_type": self.market_type,
                      "reason": reason},
            rationale=f"uninformed prior: {reason}", data_as_of=time.time())
