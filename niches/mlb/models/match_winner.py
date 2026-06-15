"""MLB single-game match-winner quant model.

Single responsibility: compute P(subject team beats opponent) for one specific
game from season-to-date statistics, using established sabermetric methods — not
a 0.500 placeholder. Contains NO references to chess, cs2, or any other niche.

The method, in order:
  1. Pythagorean win expectancy (RS^e / (RS^e + RA^e)) — each team's baseline
     true-talent win rate from runs scored / allowed.
  2. Log5 — combine the two teams' win rates into a head-to-head probability.
  3. Starting-pitcher adjustment — shift by the gap between the two announced
     starters, capped. Sprint 14: prefer FIP (FanGraphs, via pybaseball) over
     ERA — FIP isolates pitcher skill from luck and predicts short windows far
     better — and fall back to ERA when FIP is unavailable.
  4. Park factor (Sprint 14) — extreme run environments (Coors, Petco) add
     variance, shrinking the favorite toward 0.5.
  5. Weather (Sprint 14, outdoor stadiums only) — wind blowing out favors the
     better offense; cold favors the better run-prevention team; high rain
     probability cuts confidence (reliever availability / postponement risk).
  6. Home-field advantage — a flat MLB-historical ~0.04 to the home team.

Every Sprint-14 enrichment is OPTIONAL: when its source (pybaseball, open_meteo)
is absent or unhealthy the adjustment is simply 0.0 and the model degrades to the
Sprint-13 pythag+log5+ERA+home baseline. The AI researcher refines further with
what the quant still can't see (injuries, bullpen state, lineups, breaking news).
"""

from __future__ import annotations

import logging
import time

from engine.confidence import compute_confidence
from engine.prediction import Prediction
from niches.base import QuantModel
from niches.mlb.known_teams import team_context

log = logging.getLogger(__name__)

# Sprint 14 bumped the model to v2: the algorithm now folds in FIP, park
# factors, and weather, so calibration must accrue against a fresh key rather
# than mixing with the Sprint-13 ERA-only history.
MODEL_NAME = "mlb_match_winner_v2"


class MLBMatchWinnerModel(QuantModel):
    # Empirical constants (update LEAGUE_AVG_ERA annually).
    PYTHAGOREAN_EXPONENT = 1.83
    HOME_FIELD_ADVANTAGE = 0.04
    MAX_PITCHER_ADJUSTMENT = 0.12
    PITCHER_GAP_COEFF = 0.03          # prob shift per run of ERA/FIP gap
    LEAGUE_AVG_ERA = 4.10
    # Park factor: ~100 = league average. Extreme parks shrink the favorite
    # toward 0.5 (more variance); the shrink is deliberately small and capped.
    LEAGUE_AVG_PARK_FACTOR = 100.0
    PARK_SHRINK_COEFF = 0.30          # shrink per unit of |factor-100|/100
    MAX_PARK_SHRINK = 0.06
    # Weather (outdoor only).
    WIND_OUT_MIN_MPH = 10.0
    WIND_OUT_ADJUSTMENT = 0.015       # toward the better offense
    COLD_THRESHOLD_F = 55.0
    COLD_ADJUSTMENT = 0.015           # toward the better run-prevention team
    RAIN_PROB_THRESHOLD = 0.50
    RAIN_CONFIDENCE_FACTOR = 0.80     # multiply confidence on a likely-rain game
    # Final clamp — no MLB regular-season game predicts outside this band.
    MIN_PROB = 0.10
    MAX_PROB = 0.90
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
        return ["starting_pitchers", "home_field", "park_factor", "weather"]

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
            # The team-stats fetch came back without runs for at least one side,
            # so pythag/log5 has nothing to compute and we honestly abstain (a
            # 0.500 placeholder would poison calibration). Log the team ids,
            # season, and the raw stats dicts at WARNING so the operator can see
            # WHICH side is empty and whether it's a fetch/parse miss vs the
            # Stats API genuinely having no current-season data yet — instead of
            # a bare "missing team runs". When the API truly has nothing, the AI
            # standalone path still prices the market.
            log.warning(
                "mlb_match_winner: abstaining on %s (missing team runs) — "
                "season=%s, team_a=%s(id=%s) runs=%s/%s, "
                "team_b=%s(id=%s) runs=%s/%s; stats_a=%r stats_b=%r",
                market.market_id, stats_a.get("season") or stats_b.get("season"),
                team_a.get("canonical_name"), team_a.get("team_id"), rs_a, ra_a,
                team_b.get("canonical_name"), team_b.get("team_id"), rs_b, ra_b,
                stats_a, stats_b)
            return None

        pyth_a = self._pythagorean(rs_a, ra_a)
        pyth_b = self._pythagorean(rs_b, ra_b)
        log5 = self._log5(pyth_a, pyth_b)
        prob = log5

        # 3. Starting-pitcher adjustment (FIP-preferred, ERA fallback; optional).
        pitcher_adj, have_pitchers, pitcher_stat = self._pitcher_adjustment(
            metadata, mlb_api, context, team_a, team_b)
        prob += pitcher_adj

        # 4. Park factor (optional) — extreme parks shrink the favorite toward 0.5.
        is_home = bool(metadata.get("is_home", False))
        home_team = team_a if is_home else team_b
        park_shrink, park_factor = self._park_factor_shrink(context, home_team)
        if park_shrink:
            prob = 0.5 + (prob - 0.5) * (1.0 - park_shrink)

        # 5. Weather (optional, outdoor only).
        weather_adj, weather_info = self._weather_adjustment(
            context, metadata, home_team, stats_a, stats_b, team_a, team_b)
        prob += weather_adj

        # 6. Home-field advantage.
        home_adj = self.HOME_FIELD_ADVANTAGE if is_home else -self.HOME_FIELD_ADVANTAGE
        prob += home_adj

        prob = max(self.MIN_PROB, min(self.MAX_PROB, prob))

        sample = (stats_a.get("games_played") or 0) + (stats_b.get("games_played")
                                                       or 0)
        have_weather = bool(weather_info)
        comps = self._confidence(stats_a, stats_b, have_pitchers, have_weather,
                                 park_factor is not None, context, sample)
        confidence = comps.overall
        if weather_info.get("rain_likely"):
            confidence *= self.RAIN_CONFIDENCE_FACTOR

        return Prediction(
            niche="mlb", market_id=market.market_id, venue=market.venue,
            quant_prob=prob, model_name=self.model_name,
            confidence=confidence, confidence_components=comps.as_dict(),
            features={
                "market_type": self.market_type,
                "subject_team": team_a["canonical_name"],
                "opponent_team": team_b["canonical_name"],
                "pythagorean_a": round(pyth_a, 4),
                "pythagorean_b": round(pyth_b, 4),
                "pitcher_adjustment": round(pitcher_adj, 4) if have_pitchers
                else None,
                "pitcher_stat": pitcher_stat,    # 'FIP' | 'ERA' | None
                "park_factor": park_factor,
                "park_shrink": round(park_shrink, 4) if park_shrink else None,
                "weather_adjustment": round(weather_adj, 4) if weather_adj else None,
                "weather": weather_info or None,
                "home_field": home_adj,
                "is_home": is_home,
                "combined_games_played": sample,
            },
            rationale=(
                f"{team_a['canonical_name']} vs {team_b['canonical_name']}: "
                f"pythag {pyth_a:.3f} vs {pyth_b:.3f} → log5 {log5:.3f}"
                + (f", {pitcher_stat}_adj {pitcher_adj:+.3f}" if have_pitchers
                   else "")
                + (f", park({park_factor:.0f}) shrink -{park_shrink:.3f}"
                   if park_shrink else "")
                + (f", weather {weather_adj:+.3f}" if weather_adj else "")
                + f", home {home_adj:+.3f} → P={prob:.3f}"),
            data_as_of=time.time())

    # ----------------------------------------------------------- internals
    def _pitcher_adjustment(self, metadata, mlb_api, context, team_a, team_b):
        """Probable-starter adjustment. Prefers the FIP gap (FanGraphs, via the
        pybaseball source) and falls back to the ERA gap. Returns
        ``(adjustment, have_pitchers, stat_label)`` where stat_label is 'FIP',
        'ERA', or None. Fully optional — any miss yields (0.0, False, None)."""
        sub_id, opp_id, sub_name, opp_name = self._pitcher_ids_and_names(
            metadata, mlb_api, team_a, team_b)
        try:
            pa = mlb_api.get_pitcher_season_stats(sub_id) if sub_id else None
            pb = mlb_api.get_pitcher_season_stats(opp_id) if opp_id else None
        except Exception as exc:  # noqa: BLE001 — pitcher data is optional
            log.info("mlb: pitcher stat fetch failed: %s", exc)
            pa = pb = None

        # Prefer FIP from pybaseball (skill, not luck) when both starters resolve.
        fip_a = self._pitcher_fip(context, sub_name)
        fip_b = self._pitcher_fip(context, opp_name)
        if fip_a is not None and fip_b is not None:
            gap = fip_b - fip_a    # subject's edge when its FIP is lower
            return self._cap_pitcher(gap), True, "FIP"

        # Fall back to the Stats API ERA gap (Sprint-13 behavior).
        era_a = (pa or {}).get("ERA")
        era_b = (pb or {}).get("ERA")
        if era_a is not None and era_b is not None:
            return self._cap_pitcher(era_b - era_a), True, "ERA"
        return 0.0, False, None

    def _cap_pitcher(self, gap: float) -> float:
        return max(-self.MAX_PITCHER_ADJUSTMENT,
                   min(self.MAX_PITCHER_ADJUSTMENT, gap * self.PITCHER_GAP_COEFF))

    @staticmethod
    def _pitcher_fip(context, pitcher_name):
        """FIP for a named starter via the pybaseball source, or None. Degrades
        cleanly when the source is absent/unhealthy or the name doesn't match."""
        pyb = context.get("pybaseball_source")
        if pyb is None or not pitcher_name or not hasattr(pyb,
                                                          "get_pitcher_advanced"):
            return None
        try:
            stats = pyb.get_pitcher_advanced(pitcher_name)
        except Exception as exc:  # noqa: BLE001 — advanced stats are optional
            log.info("mlb: pybaseball FIP lookup for %r failed: %s",
                     pitcher_name, exc)
            return None
        return (stats or {}).get("FIP")

    def _pitcher_ids_and_names(self, metadata, mlb_api, team_a, team_b):
        """(subject_id, opponent_id, subject_name, opponent_name). Prefers
        explicit metadata ids/names; otherwise reads the schedule by date + team
        ids. Any field may be None."""
        sub_id = metadata.get("probable_pitcher_subject_id")
        opp_id = metadata.get("probable_pitcher_opponent_id")
        sub_name = metadata.get("probable_pitcher_subject")
        opp_name = metadata.get("probable_pitcher_opponent")
        if sub_id and opp_id and sub_name and opp_name:
            return sub_id, opp_id, sub_name, opp_name
        game_date = metadata.get("game_date")
        if not game_date or not hasattr(mlb_api, "get_schedule"):
            return sub_id, opp_id, sub_name, opp_name
        try:
            games = mlb_api.get_schedule(game_date) or []
        except Exception as exc:  # noqa: BLE001
            log.info("mlb: schedule fetch for pitchers failed: %s", exc)
            return sub_id, opp_id, sub_name, opp_name
        ids = {team_a["team_id"], team_b["team_id"]}
        for g in games:
            if {g.get("home_id"), g.get("away_id")} != ids:
                continue
            if metadata.get("is_home"):
                return (g.get("probable_pitcher_home_id"),
                        g.get("probable_pitcher_away_id"),
                        g.get("probable_pitcher_home"),
                        g.get("probable_pitcher_away"))
            return (g.get("probable_pitcher_away_id"),
                    g.get("probable_pitcher_home_id"),
                    g.get("probable_pitcher_away"),
                    g.get("probable_pitcher_home"))
        return sub_id, opp_id, sub_name, opp_name

    def _park_factor_shrink(self, context, home_team):
        """(shrink, park_factor) for the home stadium. The shrink pulls the
        favorite toward 0.5 in proportion to how extreme the run environment is.
        (0.0, None) when pybaseball is absent/unhealthy or the park isn't found."""
        pyb = context.get("pybaseball_source")
        if pyb is None or not hasattr(pyb, "get_park_factors"):
            return 0.0, None
        ctx = team_context((home_team or {}).get("team_id"))
        try:
            factors = pyb.get_park_factors() or {}
        except Exception as exc:  # noqa: BLE001 — park factors are optional
            log.info("mlb: park factor fetch failed: %s", exc)
            return 0.0, None
        if not factors:
            return 0.0, None
        # Park-factor dicts key on team abbreviation or stadium name depending on
        # the pybaseball version — try the home team's short code, then its
        # stadium name.
        factor = factors.get((home_team or {}).get("kalshi_short"))
        if factor is None and ctx:
            factor = factors.get(ctx.get("stadium"))
        if factor is None:
            return 0.0, None
        try:
            factor = float(factor)
        except (TypeError, ValueError):
            return 0.0, None
        deviation = abs(factor - self.LEAGUE_AVG_PARK_FACTOR) \
            / self.LEAGUE_AVG_PARK_FACTOR
        shrink = min(self.MAX_PARK_SHRINK, deviation * self.PARK_SHRINK_COEFF)
        return shrink, factor

    def _weather_adjustment(self, context, metadata, home_team, stats_a, stats_b,
                            team_a, team_b):
        """(adjustment, info) for an outdoor game. Wind blowing out favors the
        better offense; cold favors the better run-prevention team; high rain
        probability flags reduced confidence. (0.0, {}) for domes or when the
        weather source is absent/unhealthy."""
        source = context.get("open_meteo")
        if source is None or not hasattr(source, "get_game_time_weather"):
            return 0.0, {}
        ctx = team_context((home_team or {}).get("team_id"))
        if not ctx or ctx.get("is_dome"):
            return 0.0, {}
        when = metadata.get("game_datetime") or metadata.get("game_date")
        try:
            weather = source.get_game_time_weather(
                ctx["stadium_lat"], ctx["stadium_lng"], when)
        except Exception as exc:  # noqa: BLE001 — weather is optional
            log.info("mlb: weather lookup failed: %s", exc)
            return 0.0, {}
        if not weather:
            return 0.0, {}

        adj = 0.0
        info: dict = {"stadium": ctx.get("stadium"),
                      "temperature_f": weather.get("temperature_f"),
                      "wind_speed_mph": weather.get("wind_speed_mph"),
                      "wind_direction_deg": weather.get("wind_direction_deg")}

        # Direction of the subject's run-scoring / run-prevention edge.
        off_sign = self._team_edge_sign(stats_a.get("runs_scored"),
                                        stats_a.get("games_played"),
                                        stats_b.get("runs_scored"),
                                        stats_b.get("games_played"))
        # Lower runs allowed per game = better run prevention → positive sign for
        # the subject means subject prevents runs better.
        def_sign = -self._team_edge_sign(stats_a.get("runs_allowed"),
                                         stats_a.get("games_played"),
                                         stats_b.get("runs_allowed"),
                                         stats_b.get("games_played"))

        wind = weather.get("wind_speed_mph")
        if (wind is not None and wind >= self.WIND_OUT_MIN_MPH
                and self._wind_blowing_out(weather.get("wind_direction_deg"))):
            adj += off_sign * self.WIND_OUT_ADJUSTMENT
            info["wind_blowing_out"] = True

        temp = weather.get("temperature_f")
        if temp is not None and temp < self.COLD_THRESHOLD_F:
            adj += def_sign * self.COLD_ADJUSTMENT
            info["cold"] = True

        rain = weather.get("precipitation_probability")
        if rain is not None and rain >= self.RAIN_PROB_THRESHOLD:
            info["rain_likely"] = True

        return adj, info

    @staticmethod
    def _team_edge_sign(total_a, games_a, total_b, games_b) -> float:
        """+1 when team A's per-game rate exceeds B's, -1 when below, 0 when
        equal or unknown. Used to point a weather nudge at the right team."""
        if None in (total_a, total_b) or not games_a or not games_b:
            return 0.0
        rate_a = float(total_a) / float(games_a)
        rate_b = float(total_b) / float(games_b)
        if rate_a > rate_b:
            return 1.0
        if rate_a < rate_b:
            return -1.0
        return 0.0

    @staticmethod
    def _wind_blowing_out(direction_deg) -> bool:
        """True when the wind is from the S/SW/SE quadrant (~135-225°), which at
        most parks blows out toward the outfield. A coarse, generic heuristic."""
        if direction_deg is None:
            return False
        try:
            d = float(direction_deg) % 360
        except (TypeError, ValueError):
            return False
        return 135.0 <= d <= 225.0

    def _confidence(self, stats_a, stats_b, have_pitchers, have_weather,
                    have_park, context, sample):
        memory = context.get("memory")
        brier, n = (memory.get_model_calibration(
            "mlb", self.model_name, self.market_type) if memory else (None, 0))
        return compute_confidence(
            required_features_present={
                "team_a_strength": stats_a.get("runs_scored") is not None,
                "team_b_strength": stats_b.get("runs_scored") is not None,
            },
            optional_features_present={
                "starting_pitchers": have_pitchers,
                "home_field": True,
                "park_factor": have_park,
                "weather": have_weather,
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
