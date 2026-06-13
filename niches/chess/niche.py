"""Chess niche: the reference Niche implementation."""

from __future__ import annotations

import logging
import time
from typing import Optional

from config import cfg_get
from data_sources import get_source
from engine.prediction import Prediction
from niches.base import Niche
from niches.chess import model as chess_model
from niches.chess.config import ChessConfig
from niches.chess.features import (
    MatchupFeatures,
    build_player_features,
    infer_time_control,
    parse_matchup,
)
from venues.base import Market

log = logging.getLogger(__name__)


class ChessNiche(Niche):
    name = "chess"
    data_source_names = ["lichess", "chesscom"]

    def __init__(self, config) -> None:
        super().__init__(config)
        self.chess_cfg = ChessConfig()
        self._last_data_at = 0.0

    def match_market(self, market: Market) -> bool:
        text = f"{market.title} {market.niche_hint}".lower()
        keywords = cfg_get(self.chess_cfg, "market_keywords", ["chess"])
        return any(k in text for k in keywords)

    def predict(self, market: Market) -> Optional[Prediction]:
        matchup = parse_matchup(market.title, self.chess_cfg)
        if matchup is None:
            log.debug("chess: cannot parse matchup from %r", market.title)
            return None
        user_a, user_b = matchup
        tc = infer_time_control(market.title, self.chess_cfg)

        lichess = get_source("lichess")
        if lichess is None:
            log.warning("chess: lichess source not registered")
            return None
        try:
            ratings = (lichess.get({"kind": "player", "username": user_a})
                       + lichess.get({"kind": "player", "username": user_b}))
            games = (lichess.get({"kind": "recent_games", "username": user_a})
                     + lichess.get({"kind": "recent_games", "username": user_b}))
        except Exception as exc:  # noqa: BLE001 — a dead feed must not kill the scan
            log.warning("chess: data fetch failed for %s/%s: %s", user_a, user_b, exc)
            return None

        feats_a = build_player_features(user_a, tc, ratings, games)
        feats_b = build_player_features(user_b, tc, ratings, games)
        if feats_a is None or feats_b is None:
            log.info("chess: missing %s rating for %s or %s", tc, user_a, user_b)
            return None

        self._last_data_at = max(
            (r.get("fetched_at", 0.0) for r in ratings), default=time.time()
        )
        features = MatchupFeatures(feats_a, feats_b, tc, self._last_data_at)
        prob, confidence, rationale = chess_model.win_probability(
            features, self.chess_cfg
        )
        return Prediction(
            niche=self.name,
            market_id=market.market_id,
            venue=market.venue,
            quant_prob=prob,
            model_name=chess_model.MODEL_NAME,
            confidence=confidence,
            features=features.to_dict(),
            rationale=rationale,
            data_as_of=self._last_data_at,
        )

    def backtest(self, limit: int = 200) -> dict:
        return chess_model.backtest(self.chess_cfg, limit)

    def data_freshness(self) -> float:
        return self._last_data_at or time.time()
