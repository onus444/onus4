"""MLB over/under total-runs quant model.

Single responsibility: estimate P(total runs in a game > threshold). Models each
side's expected runs as that team's offense against the opponent's defense,
relative to the league run environment, then treats total runs as Poisson with
the summed rate to get the over probability. Real signal (team run rates), not a
placeholder prior.
"""

from __future__ import annotations

import logging
import math
import time

from data_normalization.canonical_shapes import record_consulted
from engine.confidence import compute_confidence
from engine.prediction import Prediction
from niches.base import QuantModel

log = logging.getLogger(__name__)

MODEL_NAME = "mlb_total_runs_v1"


class MLBTotalRunsModel(QuantModel):
    LEAGUE_AVG_RUNS_PER_GAME = 4.5   # per team; ~9.0 combined

    def __init__(self, mlb_api=None, team_resolver=None) -> None:
        self.mlb_api = mlb_api
        self.team_resolver = team_resolver

    @property
    def model_name(self) -> str:
        return MODEL_NAME

    @property
    def market_type(self) -> str:
        return "total_runs"

    @property
    def required_features(self) -> list[str]:
        return ["threshold", "team_run_rates"]

    @property
    def optional_features(self) -> list[str]:
        return ["starting_pitchers"]

    # ------------------------------------------------------------------
    def predict(self, market, metadata, context) -> Prediction | None:
        threshold = metadata.get("threshold")
        if threshold is None:
            return None  # can't price an over/under without a line

        resolver = context.get("mlb_team_resolver") or self.team_resolver
        mlb = (context.get("normalizers") or {}).get("mlb_stats_api")
        if resolver is None or mlb is None:
            return None

        team_a = resolver.resolve(metadata.get("home_team")
                                  or metadata.get("team_a"))
        team_b = resolver.resolve(metadata.get("away_team")
                                  or metadata.get("team_b"))
        if team_a is None or team_b is None:
            return None

        stats_a = mlb.get_team_stats(team_a["team_id"])
        stats_b = mlb.get_team_stats(team_b["team_id"])
        record_consulted(context, stats_a.meta, stats_b.meta)
        if not stats_a.has_runs_data() or not stats_b.has_runs_data():
            log.info("mlb_total_runs: abstaining on %s — team stats empty "
                     "(a:[%s] b:[%s])", market.market_id,
                     stats_a.meta.empty_reason, stats_b.meta.empty_reason)
            return None
        off_a = self._per_game(stats_a.points_scored, stats_a.games_played)
        def_a = self._per_game(stats_a.points_allowed, stats_a.games_played)
        off_b = self._per_game(stats_b.points_scored, stats_b.games_played)
        def_b = self._per_game(stats_b.points_allowed, stats_b.games_played)
        if None in (off_a, def_a, off_b, def_b):
            return None

        lg = self.LEAGUE_AVG_RUNS_PER_GAME
        exp_a = off_a * def_b / lg     # A's offense vs B's defense
        exp_b = off_b * def_a / lg     # B's offense vs A's defense
        lam = max(0.1, exp_a + exp_b)

        prob_over = self._poisson_over(lam, float(threshold))

        # Bookmaker-consensus anchor (optional): when the sportsbook totals line
        # matches this market's threshold, blend our Poisson over-probability
        # toward the de-vigged consensus over-probability. A mismatched line is
        # skipped (a consensus over-prob at a different number isn't comparable),
        # so consensus only ever sharpens, never distorts.
        consensus_info = self._consensus_blend(context, team_a, team_b,
                                               float(threshold))
        if consensus_info:
            w = consensus_info["weight"]
            prob_over = (1.0 - w) * prob_over + w * consensus_info["prob_over"]

        prob_over = max(0.05, min(0.95, prob_over))

        sample = (stats_a.games_played or 0) + (stats_b.games_played or 0)
        memory = context.get("memory")
        brier, n = (memory.get_model_calibration(
            "mlb", self.model_name, self.market_type) if memory else (None, 0))
        comps = compute_confidence(
            required_features_present={
                "threshold": True,
                "team_run_rates": True,
            },
            optional_features_present={"starting_pitchers": False},
            historical_brier=brier, settled_sample_size=n)

        return Prediction(
            niche="mlb", market_id=market.market_id, venue=market.venue,
            quant_prob=prob_over, model_name=self.model_name,
            confidence=comps.overall, confidence_components=comps.as_dict(),
            features={
                "market_type": self.market_type,
                "threshold": threshold,
                "expected_runs_total": round(lam, 3),
                "expected_runs_home": round(exp_a, 3),
                "expected_runs_away": round(exp_b, 3),
                "consensus_prob_over": (consensus_info["prob_over"]
                                        if consensus_info else None),
                "consensus_total_line": (consensus_info["point"]
                                         if consensus_info else None),
                "consensus_weight": (consensus_info["weight"]
                                     if consensus_info else None),
                "combined_games_played": sample,
            },
            rationale=(
                f"total runs: E[home]={exp_a:.2f} + E[away]={exp_b:.2f} = "
                f"{lam:.2f} expected; Poisson P(total > {threshold}) "
                f"= {prob_over:.3f}"),
            data_as_of=time.time())

    # ------------------------------------------------------ consensus prior
    # Only blend when the book's line is essentially the same number as the
    # market threshold; a half-run apart is a different bet.
    _LINE_MATCH_TOLERANCE = 0.5

    def _consensus_blend(self, context, team_a, team_b, threshold: float):
        """``{prob_over, point, weight}`` for the totals-consensus anchor, or
        None when unavailable or the lines don't match."""
        consensus = context.get("mlb_consensus")
        blend_w = context.get("mlb_consensus_blend_weight", 0.0) or 0.0
        if consensus is None or blend_w <= 0:
            return None
        try:
            gc = consensus.for_game(team_a.get("team_id"),
                                    team_b.get("team_id"), subject_is_home=True)
        except Exception as exc:  # noqa: BLE001 — consensus is optional
            log.info("mlb_total_runs: consensus lookup failed: %s", exc)
            return None
        if gc is None or not gc.has_total:
            return None
        if abs(float(gc.total_point) - threshold) > self._LINE_MATCH_TOLERANCE:
            return None
        weight = blend_w * min(1.0, max(1, gc.books) / 3.0)
        return {"prob_over": round(gc.prob_over, 4),
                "point": gc.total_point, "weight": round(weight, 3)}

    # ----------------------------------------------------------- internals
    @staticmethod
    def _per_game(total, games):
        if total is None or not games:
            return None
        return float(total) / float(games)

    @staticmethod
    def _poisson_over(lam: float, threshold: float) -> float:
        """P(X > threshold) for X ~ Poisson(lam). For a .5 line this is exactly
        P(X >= ceil(threshold)); for an integer line it's P(X >= line+1)."""
        k = math.floor(threshold)
        # cdf(k) = sum_{i=0}^{k} e^-lam lam^i / i!
        term = math.exp(-lam)
        cdf = term
        for i in range(1, k + 1):
            term *= lam / i
            cdf += term
        return max(0.0, 1.0 - cdf)
