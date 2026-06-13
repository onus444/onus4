"""Esports niche implementation."""

from __future__ import annotations

import logging
import time
from typing import Optional

from config import cfg_get
from data_sources import get_source
from engine.prediction import Prediction
from niches.base import Niche
from niches.esports import model as es_model
from niches.esports.config import EsportsConfig
from niches.esports.features import parse_teams
from venues.base import Market

log = logging.getLogger(__name__)


class EsportsNiche(Niche):
    name = "esports"
    data_source_names = ["esports"]

    def __init__(self, config) -> None:
        super().__init__(config)
        self.es_cfg = EsportsConfig()
        self._last_data_at = 0.0

    def match_market(self, market: Market) -> bool:
        text = f" {market.title} {market.niche_hint} ".lower()
        keywords = cfg_get(self.es_cfg, "market_keywords", ["esports"])
        return any(k in text for k in keywords)

    def predict(self, market: Market) -> Optional[Prediction]:
        teams = parse_teams(market.title, self.es_cfg)
        if teams is None:
            log.debug("esports: cannot parse teams from %r", market.title)
            return None
        team_a, team_b = teams

        source = get_source("esports")
        if source is None:
            log.warning("esports: source not registered")
            return None
        try:
            matches = source.get({"kind": "matches", "game": "cs2"})
        except Exception as exc:  # noqa: BLE001
            log.warning("esports: match fetch failed: %s", exc)
            return None
        if not matches:
            return None

        self._last_data_at = max((m.get("fetched_at", 0.0) for m in matches),
                                 default=time.time())
        result = es_model.win_probability(team_a, team_b, matches, self.es_cfg)
        if result is None:
            log.info("esports: insufficient history for %s vs %s", team_a, team_b)
            return None
        prob, confidence, rationale, features = result
        return Prediction(
            niche=self.name,
            market_id=market.market_id,
            venue=market.venue,
            quant_prob=prob,
            model_name=es_model.MODEL_NAME,
            confidence=confidence,
            features=features,
            rationale=rationale,
            data_as_of=self._last_data_at,
        )

    def backtest(self, limit: int = 200) -> dict:
        source = get_source("esports")
        if source is None:
            return {"model": es_model.MODEL_NAME, "n": 0, "error": "source missing"}
        matches = source.get({"kind": "matches", "game": "cs2"})
        return es_model.backtest(matches, self.es_cfg, limit)

    def data_freshness(self) -> float:
        return self._last_data_at or time.time()
