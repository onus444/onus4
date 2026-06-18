"""MLB series-winner quant model.

Single responsibility: P(subject team wins a multi-game series vs opponent).
Computes a per-game win probability from season strength (Pythagorean + log5,
the same baseline as the single-game model but without home-field, since a series
alternates venues and uses several starters), then rolls it up to a series
probability with the binomial best-of-N formula.
"""

from __future__ import annotations

import logging
import math
import time

from data_normalization.canonical_shapes import record_consulted
from engine.confidence import compute_confidence
from engine.prediction import Prediction
from niches.base import QuantModel
from niches.mlb.models.match_winner import MLBMatchWinnerModel
from store.subject_ratings import SubjectRatingStore

log = logging.getLogger(__name__)

MODEL_NAME = "mlb_series_winner_v1"


class MLBSeriesWinnerModel(QuantModel):
    # Regular-season series run 3-4 games; default to a best-of-3 majority.
    DEFAULT_SERIES_GAMES = 3
    # Cap on the learned per-team residual shift (online learning from settled
    # series) — a bounded nudge, never an override of the binomial baseline.
    MAX_SUBJECT_SHIFT = 0.05

    def __init__(self, mlb_api=None, team_resolver=None) -> None:
        self.mlb_api = mlb_api
        self.team_resolver = team_resolver

    @property
    def model_name(self) -> str:
        return MODEL_NAME

    @property
    def market_type(self) -> str:
        return "series_winner"

    @property
    def required_features(self) -> list[str]:
        return ["team_a_strength", "team_b_strength"]

    @property
    def optional_features(self) -> list[str]:
        return ["head_to_head"]

    # ------------------------------------------------------------------
    def predict(self, market, metadata, context) -> Prediction | None:
        resolver = context.get("mlb_team_resolver") or self.team_resolver
        mlb = (context.get("normalizers") or {}).get("mlb_stats_api")
        if resolver is None or mlb is None:
            return None

        team_a = resolver.resolve(metadata.get("subject_team"))
        team_b = resolver.resolve(metadata.get("opponent_team"))
        if team_a is None or team_b is None:
            return None

        stats_a = mlb.get_team_stats(team_a["team_id"])
        stats_b = mlb.get_team_stats(team_b["team_id"])
        record_consulted(context, stats_a.meta, stats_b.meta)
        if not stats_a.has_runs_data() or not stats_b.has_runs_data():
            log.info("mlb_series_winner: abstaining on %s — team stats empty "
                     "(a:[%s] b:[%s])", market.market_id,
                     stats_a.meta.empty_reason, stats_b.meta.empty_reason)
            return None
        rs_a, ra_a = stats_a.points_scored, stats_a.points_allowed
        rs_b, ra_b = stats_b.points_scored, stats_b.points_allowed

        pyth_a = MLBMatchWinnerModel._pythagorean(rs_a, ra_a)
        pyth_b = MLBMatchWinnerModel._pythagorean(rs_b, ra_b)
        per_game = MLBMatchWinnerModel._log5(pyth_a, pyth_b)

        games = int(metadata.get("series_games") or self.DEFAULT_SERIES_GAMES)
        prob = self._series_prob(per_game, games)

        # Learned per-team residual (online learning from settled series).
        subject_shift = self._subject_shift(team_a, team_b, context)
        prob += subject_shift
        prob = max(0.05, min(0.95, prob))

        sample = (stats_a.games_played or 0) + (stats_b.games_played or 0)
        memory = context.get("memory")
        brier, n = (memory.get_model_calibration(
            "mlb", self.model_name, self.market_type) if memory else (None, 0))
        comps = compute_confidence(
            required_features_present={
                "team_a_strength": True, "team_b_strength": True,
            },
            optional_features_present={"head_to_head": False},
            historical_brier=brier, settled_sample_size=n)

        return Prediction(
            niche="mlb", market_id=market.market_id, venue=market.venue,
            quant_prob=prob, model_name=self.model_name,
            confidence=comps.overall, confidence_components=comps.as_dict(),
            features={
                "market_type": self.market_type,
                "subject_team": team_a["canonical_name"],
                "opponent_team": team_b["canonical_name"],
                "per_game_prob": round(per_game, 4),
                "series_games": games,
                "subject_rating_shift": round(subject_shift, 4) if subject_shift
                else None,
                "combined_games_played": sample,
            },
            rationale=(
                f"{team_a['canonical_name']} series vs "
                f"{team_b['canonical_name']}: per-game {per_game:.3f} over "
                f"best-of-{games} → P(series)={prob:.3f}"),
            data_as_of=time.time())

    # ------------------------------------------------------- learning hook
    def _subject_shift(self, team_a, team_b, context) -> float:
        """Bounded shift from the rolling per-team series residual. 0.0 without
        memory or when neither team has a settled-series track record."""
        memory = context.get("memory")
        if memory is None:
            return 0.0
        return SubjectRatingStore(memory).subject_shift(
            "mlb", self.market_type, team_a["canonical_name"],
            team_b["canonical_name"], cap=self.MAX_SUBJECT_SHIFT)

    def update_from_outcome(self, prediction_record, outcome_yes, context):
        """Online per-team learning from a settled series (mirror of the
        match_winner hook, keyed by the series market_type so series and single-
        game residuals stay separate)."""
        memory = context.get("memory")
        if memory is None:
            return
        feats = prediction_record.get("features") or {}
        subject = feats.get("subject_team")
        opponent = feats.get("opponent_team")
        if not subject or not opponent:
            return
        SubjectRatingStore(memory).record_settlement(
            "mlb", self.market_type, subject, opponent,
            prediction_record.get("quant_prob"), bool(outcome_yes))

    # ----------------------------------------------------------- internals
    @staticmethod
    def _series_prob(p: float, games: int) -> float:
        """P(win a best-of-``games`` series) given iid per-game win prob ``p`` —
        the probability of taking a majority of ``games`` games."""
        games = max(1, games)
        need = games // 2 + 1
        total = 0.0
        for k in range(need, games + 1):
            total += math.comb(games, k) * (p ** k) * ((1 - p) ** (games - k))
        return total
