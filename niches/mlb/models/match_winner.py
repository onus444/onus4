"""MLB single-game match-winner quant model.

Single responsibility: compute P(subject team beats opponent) for one specific
game from season-to-date statistics, using established sabermetric methods — not
a 0.500 placeholder. Contains NO references to chess, cs2, or any other niche.

The method, in order:
  1. Pythagorean win expectancy (RS^e / (RS^e + RA^e)) — each team's baseline
     true-talent win rate from runs scored / allowed.
  2. Log5 — combine the two teams' win rates into a head-to-head probability.
  3. Starting-pitcher adjustment — shift by the ERA gap between the two announced
     starters, capped.
  4. Home-field advantage — a flat MLB-historical ~0.04 to the home team.

The AI researcher refines this baseline with what the quant can't see (injuries,
bullpen state, weather, lineups, breaking news).
"""

from __future__ import annotations

import logging
import time

from engine.confidence import compute_confidence
from engine.prediction import Prediction
from niches.base import QuantModel

log = logging.getLogger(__name__)

MODEL_NAME = "mlb_match_winner_v1"


class MLBMatchWinnerModel(QuantModel):
    # Empirical constants (update LEAGUE_AVG_ERA annually).
    PYTHAGOREAN_EXPONENT = 1.83
    HOME_FIELD_ADVANTAGE = 0.04
    MAX_PITCHER_ADJUSTMENT = 0.12
    LEAGUE_AVG_ERA = 4.10
    # Full sample-size credit at ~120 combined team games (both teams ~mid-season).
    FULL_SAMPLE_GAMES = 120

    def __init__(self, mlb_api=None, team_resolver=None) -> None:
        self.mlb_api = mlb_api
        self.team_resolver = team_resolver

    @property
    def model_name(self) -> str:
        return MODEL_NAME

    @property
    def market_type(self) -> str:
        return "match_winner"

    @property
    def required_features(self) -> list[str]:
        return ["team_a_strength", "team_b_strength"]

    @property
    def optional_features(self) -> list[str]:
        return ["starting_pitchers", "home_field"]

    # ------------------------------------------------------------------
    def predict(self, market, metadata, context) -> Prediction | None:
        resolver = context.get("mlb_team_resolver") or self.team_resolver
        mlb_api = context.get("mlb_stats_api") or self.mlb_api
        if resolver is None or mlb_api is None:
            return None

        team_a = resolver.resolve(metadata.get("subject_team"))
        team_b = resolver.resolve(metadata.get("opponent_team"))
        if team_a is None or team_b is None:
            log.info("mlb_match_winner_v1: abstaining on %s (unresolved teams "
                     "%r / %r)", market.market_id, metadata.get("subject_team"),
                     metadata.get("opponent_team"))
            return None

        stats_a = mlb_api.get_team_season_stats(team_a["team_id"]) or {}
        stats_b = mlb_api.get_team_season_stats(team_b["team_id"]) or {}
        rs_a, ra_a = stats_a.get("runs_scored"), stats_a.get("runs_allowed")
        rs_b, ra_b = stats_b.get("runs_scored"), stats_b.get("runs_allowed")
        if None in (rs_a, ra_a, rs_b, ra_b):
            log.info("mlb_match_winner_v1: abstaining on %s (missing team runs)",
                     market.market_id)
            return None

        pyth_a = self._pythagorean(rs_a, ra_a)
        pyth_b = self._pythagorean(rs_b, ra_b)
        prob = self._log5(pyth_a, pyth_b)

        # Starting-pitcher adjustment (optional — skipped when starters unknown).
        pitcher_a, pitcher_b = self._probable_pitchers(metadata, mlb_api, team_a,
                                                       team_b)
        pitcher_adj = 0.0
        have_pitchers = bool(pitcher_a and pitcher_b)
        if have_pitchers:
            era_a = pitcher_a.get("ERA")
            era_b = pitcher_b.get("ERA")
            if era_a is not None and era_b is not None:
                era_gap = era_b - era_a   # subject's edge when its ERA is lower
                pitcher_adj = max(-self.MAX_PITCHER_ADJUSTMENT,
                                  min(self.MAX_PITCHER_ADJUSTMENT,
                                      era_gap * 0.03))
                prob += pitcher_adj
            else:
                have_pitchers = False

        # Home-field advantage.
        is_home = bool(metadata.get("is_home", False))
        home_adj = self.HOME_FIELD_ADVANTAGE if is_home else -self.HOME_FIELD_ADVANTAGE
        prob += home_adj

        prob = max(0.05, min(0.95, prob))

        sample = (stats_a.get("games_played") or 0) + (stats_b.get("games_played")
                                                       or 0)
        comps = self._confidence(stats_a, stats_b, have_pitchers, context, sample)

        return Prediction(
            niche="mlb", market_id=market.market_id, venue=market.venue,
            quant_prob=prob, model_name=self.model_name,
            confidence=comps.overall, confidence_components=comps.as_dict(),
            features={
                "market_type": self.market_type,
                "subject_team": team_a["canonical_name"],
                "opponent_team": team_b["canonical_name"],
                "pythagorean_a": round(pyth_a, 4),
                "pythagorean_b": round(pyth_b, 4),
                "pitcher_adjustment": round(pitcher_adj, 4) if have_pitchers
                else None,
                "home_field": home_adj,
                "is_home": is_home,
                "combined_games_played": sample,
            },
            rationale=(
                f"{team_a['canonical_name']} vs {team_b['canonical_name']}: "
                f"pythag {pyth_a:.3f} vs {pyth_b:.3f} → log5 "
                f"{self._log5(pyth_a, pyth_b):.3f}"
                + (f", pitcher_adj {pitcher_adj:+.3f}" if have_pitchers else "")
                + f", home {home_adj:+.3f} → P={prob:.3f}"),
            data_as_of=time.time())

    # ----------------------------------------------------------- internals
    def _probable_pitchers(self, metadata, mlb_api, team_a, team_b):
        """Resolve both probable starters' season stats. Prefers explicit ids in
        the metadata; otherwise looks the game up in the schedule by date + team
        ids. Returns (subject_pitcher|None, opponent_pitcher|None)."""
        sub_id = metadata.get("probable_pitcher_subject_id")
        opp_id = metadata.get("probable_pitcher_opponent_id")
        if not (sub_id and opp_id):
            sub_id, opp_id = self._pitchers_from_schedule(metadata, mlb_api,
                                                          team_a, team_b)
        try:
            pa = mlb_api.get_pitcher_season_stats(sub_id) if sub_id else None
            pb = mlb_api.get_pitcher_season_stats(opp_id) if opp_id else None
        except Exception as exc:  # noqa: BLE001 — pitcher data is optional
            log.info("mlb: pitcher stat fetch failed: %s", exc)
            return None, None
        return pa, pb

    def _pitchers_from_schedule(self, metadata, mlb_api, team_a, team_b):
        """Find this game in the schedule for its date and read the announced
        starters' ids, mapping home/away back to subject/opponent. Best-effort —
        returns (None, None) on any miss."""
        game_date = metadata.get("game_date")
        if not game_date or not hasattr(mlb_api, "get_schedule"):
            return None, None
        try:
            games = mlb_api.get_schedule(game_date) or []
        except Exception as exc:  # noqa: BLE001
            log.info("mlb: schedule fetch for pitchers failed: %s", exc)
            return None, None
        ids = {team_a["team_id"], team_b["team_id"]}
        for g in games:
            if {g.get("home_id"), g.get("away_id")} != ids:
                continue
            home_pid = g.get("probable_pitcher_home_id")
            away_pid = g.get("probable_pitcher_away_id")
            if metadata.get("is_home"):
                return home_pid, away_pid
            return away_pid, home_pid
        return None, None

    def _confidence(self, stats_a, stats_b, have_pitchers, context, sample):
        memory = context.get("memory")
        brier, n = (memory.get_model_calibration(
            "mlb", self.model_name, self.market_type) if memory else (None, 0))
        sample_factor = min(1.0, sample / self.FULL_SAMPLE_GAMES)
        return compute_confidence(
            required_features_present={
                "team_a_strength": stats_a.get("runs_scored") is not None,
                "team_b_strength": stats_b.get("runs_scored") is not None,
            },
            optional_features_present={
                "starting_pitchers": have_pitchers,
                "home_field": True,
            },
            historical_brier=brier, settled_sample_size=n,
            minimum_sample_for_full_credit=30)

    @classmethod
    def _pythagorean(cls, rs, ra, exp: float | None = None) -> float:
        exp = cls.PYTHAGOREAN_EXPONENT if exp is None else exp
        rs = float(rs)
        ra = float(ra)
        if rs <= 0 and ra <= 0:
            return 0.5
        denom = (rs ** exp) + (ra ** exp)
        if denom == 0:
            return 0.5
        return (rs ** exp) / denom

    @staticmethod
    def _log5(p_a: float, p_b: float) -> float:
        """Log5: P(A beats B) from A's true win rate p_a and B's p_b."""
        numerator = p_a - p_a * p_b
        denominator = p_a + p_b - 2 * p_a * p_b
        if denominator == 0:
            return 0.5
        return numerator / denominator
