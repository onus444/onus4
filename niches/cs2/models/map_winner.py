"""CS2 map-winner QuantModel (Sprint 7).

Map-level granularity is a known weakness of the match-level Elo model: it
prices a single map off the same team ratings. The confidence breakdown makes
that honest — ``per_map_data`` is declared optional and is always absent, so
feature completeness (and therefore overall confidence) is held down until a
real per-map source exists.
"""

from __future__ import annotations

import time

from config import cfg_get
from engine.confidence import compute_confidence
from engine.prediction import Prediction
from niches.base import QuantModel
from niches.cs2 import model as cs2_model
from niches.cs2.config import Cs2Config
from niches.cs2.features import resolve_teams
from niches.cs2.models.match_winner import MARKET_PRIOR_MODEL

# Map-level predictions never exceed this confidence — the match-level Elo
# can't see per-map strength, and overconfidence here is how a noisy market
# bleeds money.
_MAP_CONFIDENCE_CAP = 0.35


class Cs2MapWinnerModel(QuantModel):
    def __init__(self, config) -> None:
        self.config = config
        self.cs_cfg = Cs2Config()

    @property
    def model_name(self) -> str:
        return cs2_model.MAP_WINNER_MODEL_NAME

    @property
    def market_type(self) -> str:
        return "map_winner"

    @property
    def required_features(self) -> list[str]:
        return ["elo_a", "elo_b"]

    @property
    def optional_features(self) -> list[str]:
        return ["per_map_data", "form_a", "form_b"]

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

        memory = context.get("memory")
        brier, n = (memory.get_model_calibration(
            "cs2", self.model_name, self.market_type) if memory else (None, 0))
        comps = compute_confidence(
            required_features_present={
                "elo_a": features.get("elo_a") is not None,
                "elo_b": features.get("elo_b") is not None,
            },
            optional_features_present={
                "per_map_data": False,   # honest: no per-map source yet
                "form_a": features.get("form_a") is not None,
                "form_b": features.get("form_b") is not None,
            },
            historical_brier=brier, settled_sample_size=n)
        # Hard cap: map-level granularity is unavailable.
        capped = min(comps.overall, _MAP_CONFIDENCE_CAP)

        features = {
            **features,
            "map_number": metadata.get("map_number"),
            "market_type": self.market_type,
            "note": "match-level Elo used; per-map data not yet available",
        }
        comp_dict = comps.as_dict()
        comp_dict["overall"] = round(capped, 3)
        comp_dict["notes"] = list(comp_dict["notes"]) + [
            f"map-level cap {_MAP_CONFIDENCE_CAP}"]
        return Prediction(
            niche="cs2", market_id=market.market_id, venue=market.venue,
            quant_prob=prob, model_name=self.model_name,
            confidence=capped, confidence_components=comp_dict,
            features=features, rationale=rationale, data_as_of=time.time())

    def _uninformed(self, market, reason: str) -> Prediction:
        mid = getattr(market, "mid", None)
        return Prediction(
            niche="cs2", market_id=market.market_id, venue=market.venue,
            quant_prob=mid if mid is not None else 0.5,
            model_name=MARKET_PRIOR_MODEL, confidence=0.05,
            features={"market_mid": mid, "market_type": self.market_type,
                      "reason": reason},
            rationale=f"uninformed prior: {reason}", data_as_of=time.time())
