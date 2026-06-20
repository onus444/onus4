"""MLB single-game match-winner quant model.

Single responsibility: compute P(subject team beats opponent) for one specific
game from season-to-date statistics, using established sabermetric methods — not
a 0.500 placeholder. Contains NO references to chess, cs2, or any other niche.

The method, in order:
  1. Pythagorean win expectancy (RS^e / (RS^e + RA^e)) — each team's baseline
     true-talent win rate from runs scored / allowed.
  2. Log5 — combine the two teams' win rates into a head-to-head probability.
  3. Starting-pitcher adjustment — shift by the gap between the two announced
     starters, capped. Prefer FIP over ERA — FIP isolates pitcher skill from luck
     and predicts short windows far better. FIP is computed from the official MLB
     Stats API components first (id-keyed, always healthy), with FanGraphs (via
     pybaseball) as an optional secondary, and ERA as the final fallback.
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

from data_normalization.canonical_shapes import record_consulted
from engine.confidence import compute_confidence
from engine.prediction import Prediction
from niches.base import QuantModel
from niches.mlb.game_resolution import MLBGameResolver, resolution_from_metadata
from niches.mlb.known_teams import team_context
from niches.mlb.player_knowledge import MLBPlayerKnowledge
from store.subject_ratings import SubjectRatingStore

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
    LEAGUE_AVG_FIP = 4.10             # league-average FIP, the one-sided baseline
    # When only ONE starter's stats resolve, rate that starter against the
    # league-average baseline at reduced weight (a one-sided read is noisier than
    # a true head-to-head gap). Better than discarding a known ace-vs-unknown edge.
    ONE_SIDED_PITCHER_WEIGHT = 0.5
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
    # Starting-pitcher quality is the single largest game-level factor. When it's
    # entirely absent (neither starter resolved) the prediction rests on team
    # season strength alone, so reported confidence is discounted to stay honest
    # — a coin-flip game with no pitcher read should NOT report ~0.67. A
    # one-sided read (only one starter) gets a smaller discount.
    NO_PITCHER_CONFIDENCE_FACTOR = 0.82
    ONE_SIDED_PITCHER_CONFIDENCE_FACTOR = 0.93
    # Missing-signal probability shrink toward 0.5 — distinct from, and applied
    # ON TOP OF, the confidence discount above. A lower confidence scalar does
    # NOT change the number Brier scores; the probability does. So when the
    # single largest game-level variable (starting pitching) is unrated, pull the
    # point estimate toward a coin flip instead of pricing a full team-strength
    # favorite the model can't actually justify. The shrink is LINEAR about 0.5,
    # which keeps the two sides of a game complementary. A one-sided read (only
    # one starter rated) gets a smaller shrink than no read at all.
    NO_PITCHER_PROB_SHRINK = 0.30
    ONE_SIDED_PITCHER_PROB_SHRINK = 0.12
    # Final clamp — no MLB regular-season game predicts outside this band.
    MIN_PROB = 0.10
    MAX_PROB = 0.90
    # Cap on the learned per-team residual shift (online learning from settled
    # games) — it nudges the sabermetric baseline, never overrides it.
    MAX_SUBJECT_SHIFT = 0.05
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
        mlb = (context.get("normalizers") or {}).get("mlb_stats_api")
        if resolver is None or mlb is None:
            return None

        team_a = resolver.resolve(metadata.get("subject_team"))
        team_b = resolver.resolve(metadata.get("opponent_team"))
        if team_a is None or team_b is None:
            log.info("mlb_match_winner_v1: abstaining on %s (unresolved teams "
                     "%r / %r)", market.market_id, metadata.get("subject_team"),
                     metadata.get("opponent_team"))
            return None

        # Canonical team stats — never None, never a bare dict. The normalizer
        # reports WHY data is missing (source down vs. season not started vs.
        # parse miss), so the abstain log is actionable instead of a bare
        # "missing team runs" — and a 0.500 placeholder never poisons calibration.
        # When the data is genuinely absent the AI standalone path still prices.
        stats_a = mlb.get_team_stats(team_a["team_id"])
        stats_b = mlb.get_team_stats(team_b["team_id"])
        record_consulted(context, stats_a.meta, stats_b.meta)
        if not stats_a.has_runs_data() or not stats_b.has_runs_data():
            log.warning(
                "mlb_match_winner: abstaining on %s (no usable team runs) — "
                "team_a=%s(id=%s) [%s: %s], team_b=%s(id=%s) [%s: %s]",
                market.market_id,
                team_a.get("canonical_name"), team_a.get("team_id"),
                stats_a.meta.empty_reason, stats_a.meta.empty_detail,
                team_b.get("canonical_name"), team_b.get("team_id"),
                stats_b.meta.empty_reason, stats_b.meta.empty_detail)
            return None
        rs_a, ra_a = stats_a.points_scored, stats_a.points_allowed
        rs_b, ra_b = stats_b.points_scored, stats_b.points_allowed

        # Authoritative game resolution. In production the niche resolves once
        # before dispatch and stamps the metadata (home/away, venue, starters);
        # on a direct model call we resolve here via the SAME shared resolver, so
        # the wrong-game guard and the API-derived home/away behave identically
        # either way. A published-but-contradicting slate means we'd be pricing
        # the wrong game entirely → abstain. A not-yet-published far-future date
        # keeps the ticker-derived home/away (never suppress a far-out market).
        resolution = resolution_from_metadata(metadata)
        if resolution is None:
            resolution = MLBGameResolver(resolver, mlb_api).resolve(metadata)
            metadata = {**metadata, **resolution.metadata_patch()}
        if resolution.is_mismatch:
            log.warning("mlb_match_winner: abstaining on %s (schedule_mismatch) "
                        "— %s vs %s on %s: %s", market.market_id,
                        team_a.get("canonical_name"),
                        team_b.get("canonical_name"),
                        metadata.get("game_date"), resolution.note)
            return None
        if resolution.is_home is not None:
            is_home = resolution.is_home
        else:
            is_home = bool(metadata.get("is_home", False))
        schedule_status = resolution.status

        pyth_a = self._pythagorean(rs_a, ra_a)
        pyth_b = self._pythagorean(rs_b, ra_b)
        log5 = self._log5(pyth_a, pyth_b)
        prob = log5

        # 3. Starting-pitcher adjustment (FIP-preferred, ERA fallback; optional).
        pitcher_adj, have_pitchers, pitcher_stat = self._pitcher_adjustment(
            metadata, mlb_api, context, team_a, team_b, is_home)
        prob += pitcher_adj

        # 4. Park factor (optional) — extreme parks shrink the favorite toward 0.5.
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

        # 7. Learned per-team residual (online learning from settled games):
        #    bounded nudge toward what actually happens when our sabermetric
        #    baseline has systematically mis-rated either team.
        subject_shift = self._subject_shift(team_a, team_b, context)
        prob += subject_shift

        # 8. Missing-signal shrink toward 0.5. Starting pitching is the biggest
        # game-level factor; when the quant can't rate it the season-strength
        # edge is unverified by the most predictive single input, so the honest
        # POINT ESTIMATE moves toward a coin flip — not merely the reported
        # confidence (which Brier never sees). Linear about 0.5 preserves
        # two-sided complementarity. 0.0 when both starters are rated.
        if not have_pitchers:
            signal_shrink = self.NO_PITCHER_PROB_SHRINK
        elif pitcher_stat and pitcher_stat.endswith("*"):
            signal_shrink = self.ONE_SIDED_PITCHER_PROB_SHRINK
        else:
            signal_shrink = 0.0
        if signal_shrink:
            prob = 0.5 + (prob - 0.5) * (1.0 - signal_shrink)

        # 9. Bookmaker-consensus anchor (optional). The Odds API gives a sharp
        # external prior that already prices pitching, injuries, and lineups; we
        # blend our sabermetric estimate toward it with a modest, book-count-
        # scaled weight. The remaining DISAGREEMENT is exactly the signal the
        # edge engine monetizes against Kalshi. Absent/keyless/budget-spent →
        # no change (quant stands alone).
        consensus_info = self._consensus_blend(context, team_a, team_b, is_home)
        if consensus_info:
            w = consensus_info["weight"]
            prob = (1.0 - w) * prob + w * consensus_info["prob_subject"]

        prob = max(self.MIN_PROB, min(self.MAX_PROB, prob))

        sample = (stats_a.games_played or 0) + (stats_b.games_played or 0)
        have_weather = bool(weather_info)
        comps = self._confidence(stats_a, stats_b, have_pitchers, have_weather,
                                 park_factor is not None, context, sample)
        confidence = comps.overall
        # Discount when the dominant signal (starting pitchers) is missing or
        # only half-known, so an enrichment-starved coin-flip reports honestly.
        if not have_pitchers:
            confidence *= self.NO_PITCHER_CONFIDENCE_FACTOR
        elif pitcher_stat and pitcher_stat.endswith("*"):   # one-sided read
            confidence *= self.ONE_SIDED_PITCHER_CONFIDENCE_FACTOR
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
                # Resolved game facts surfaced for the AI researcher so it never
                # spends a data-request call re-confirming the matchup the quant
                # already validated against the MLB schedule.
                "home_team": (team_a if is_home else team_b)["canonical_name"],
                "away_team": (team_b if is_home else team_a)["canonical_name"],
                "venue": metadata.get("venue") or metadata.get("resolved_venue"),
                "probable_pitcher_subject":
                    metadata.get("probable_pitcher_subject"),
                "probable_pitcher_opponent":
                    metadata.get("probable_pitcher_opponent"),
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
                "schedule_status": schedule_status,
                "subject_rating_shift": round(subject_shift, 4) if subject_shift
                else None,
                "missing_signal_shrink": round(signal_shrink, 4) if signal_shrink
                else None,
                "consensus_prob_subject": (consensus_info["prob_subject"]
                                           if consensus_info else None),
                "consensus_books": (consensus_info["books"]
                                    if consensus_info else None),
                "consensus_weight": (consensus_info["weight"]
                                     if consensus_info else None),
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
                + (f", learned {subject_shift:+.3f}" if subject_shift else "")
                + (f", no-pitcher shrink ×{1.0 - signal_shrink:.2f}"
                   if signal_shrink else "")
                + (f", consensus {consensus_info['prob_subject']:.3f}"
                   f"×{consensus_info['weight']:.2f}" if consensus_info else "")
                + f", home {home_adj:+.3f} → P={prob:.3f}"),
            data_as_of=time.time())

    # ------------------------------------------------------ consensus prior
    def _consensus_blend(self, context, team_a, team_b, is_home):
        """``{prob_subject, books, weight}`` for the bookmaker-consensus anchor,
        or None when consensus is unavailable or disabled. The blend weight is
        the configured ceiling scaled by how many books backed the line, so a
        thin one-book consensus nudges less than a deep market."""
        consensus = context.get("mlb_consensus")
        blend_w = context.get("mlb_consensus_blend_weight", 0.0) or 0.0
        if consensus is None or blend_w <= 0:
            return None
        try:
            gc = consensus.for_game(team_a.get("team_id"),
                                    team_b.get("team_id"), is_home)
        except Exception as exc:  # noqa: BLE001 — consensus is optional
            log.info("mlb_match_winner: consensus lookup failed: %s", exc)
            return None
        if gc is None or not gc.has_match_winner:
            return None
        weight = blend_w * min(1.0, max(1, gc.books) / 3.0)
        return {"prob_subject": round(gc.prob_subject, 4), "books": gc.books,
                "weight": round(weight, 3)}

    # ------------------------------------------------------- learning hook
    def _subject_shift(self, team_a, team_b, context) -> float:
        """Bounded shift from the rolling per-team residual learned at
        settlement. 0.0 without memory or when neither team has a track record."""
        memory = context.get("memory")
        if memory is None:
            return 0.0
        return SubjectRatingStore(memory).subject_shift(
            "mlb", self.market_type, team_a["canonical_name"],
            team_b["canonical_name"], cap=self.MAX_SUBJECT_SHIFT)

    def update_from_outcome(self, prediction_record, outcome_yes, context):
        """Online per-team learning: fold this settled game's residual into both
        teams' rolling ratings so the next prediction is sharper. Best-effort —
        the settlement poller guards against exceptions, and missing memory or
        subjects simply skips the update."""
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
    def _player_knowledge(context, mlb_api):
        """The persistent MLB player knowledge layer when memory is wired, else
        None. Read-through cache over the ``mlb_players`` store + the live Stats
        API: resolves/remembers player ids and caches FIP/ERA. Absent (None) in
        unit contexts with no memory, so the model degrades to the live path."""
        memory = context.get("memory")
        repo = getattr(memory, "mlb_players", None) if memory is not None \
            else None
        if repo is None:
            return None
        return MLBPlayerKnowledge(repo, mlb_api)

    def _pitcher_adjustment(self, metadata, mlb_api, context, team_a, team_b,
                            is_home):
        """Probable-starter adjustment, preferring the FIP gap (skill, not luck)
        and falling back to the ERA gap. FIP is sourced first from the official
        MLB Stats API (computed from its components, keyed by reliable player_id),
        then from FanGraphs via pybaseball as an optional secondary. Returns
        ``(adjustment, have_pitchers, stat_label)`` where stat_label is e.g.
        'FIP', 'ERA', or 'FIP*' (one-sided vs league average). Fully optional —
        only (0.0, False, None) when NEITHER starter resolves at all.

        Two-sided gaps (both starters' stats present) are preferred; when only
        one starter resolves we still rate it against the league-average baseline
        at reduced weight, rather than discarding a real ace-vs-unknown edge —
        the historical 'null on nearly every game' failure mode came from
        requiring BOTH sides."""
        sub_id, opp_id, sub_name, opp_name = self._pitcher_ids_and_names(
            metadata, mlb_api, team_a, team_b, is_home)

        # Persistent player knowledge FIRST: it resolves a missing player id from
        # the starter's name (and remembers it), serves a fresh cached FIP/ERA,
        # or fetches the official id-keyed component-FIP and caches it. This is
        # what lets a starter the schedule named but didn't stamp with an id
        # still get rated — the main cause of the historical pitcher_adjustment=
        # null. When there's no memory wired (most unit tests), it's absent and
        # we use the live normalizer exactly as before.
        know = self._player_knowledge(context, mlb_api)
        if know is not None:
            fip_a, era_a, rid_a = know.pitcher_fip_era(
                sub_name, sub_id, team_a.get("team_id"))
            fip_b, era_b, rid_b = know.pitcher_fip_era(
                opp_name, opp_id, team_b.get("team_id"))
            sub_id = sub_id or rid_a
            opp_id = opp_id or rid_b
            pa = pb = None      # knowledge already consulted the official source
        else:
            mlb = (context.get("normalizers") or {}).get("mlb_stats_api")
            pa = mlb.get_pitcher_stats(sub_id) if (mlb and sub_id) else None
            pb = mlb.get_pitcher_stats(opp_id) if (mlb and opp_id) else None
            record_consulted(context, getattr(pa, "meta", None),
                             getattr(pb, "meta", None))
            fip_a = pa.extras.get("FIP") if (pa and not pa.meta.is_empty) \
                else None
            fip_b = pb.extras.get("FIP") if (pb and not pb.meta.is_empty) \
                else None
            era_a = pa.extras.get("ERA") if (pa and not pa.meta.is_empty) \
                else None
            era_b = pb.extras.get("ERA") if (pb and not pb.meta.is_empty) \
                else None

        # FanGraphs (via pybaseball), by name, as the final fallback for any
        # side whose FIP neither knowledge nor the official API resolved.
        if fip_a is None:
            fip_a = self._pitcher_fip(context, sub_name)
        if fip_b is None:
            fip_b = self._pitcher_fip(context, opp_name)

        # 1. Two-sided FIP gap — the strongest signal (skill vs skill).
        if fip_a is not None and fip_b is not None:
            return self._cap_pitcher(fip_b - fip_a), True, "FIP"
        # 2. Two-sided ERA gap (Sprint-13 behavior) — real data on both sides.
        if era_a is not None and era_b is not None:
            return self._cap_pitcher(era_b - era_a), True, "ERA"
        # 3. One-sided FIP vs league average — rate the known starter alone.
        if fip_a is not None or fip_b is not None:
            a = fip_a if fip_a is not None else self.LEAGUE_AVG_FIP
            b = fip_b if fip_b is not None else self.LEAGUE_AVG_FIP
            return (self._cap_pitcher(b - a, self.ONE_SIDED_PITCHER_WEIGHT),
                    True, "FIP*")
        # 4. One-sided ERA vs league average.
        if era_a is not None or era_b is not None:
            a = era_a if era_a is not None else self.LEAGUE_AVG_ERA
            b = era_b if era_b is not None else self.LEAGUE_AVG_ERA
            return (self._cap_pitcher(b - a, self.ONE_SIDED_PITCHER_WEIGHT),
                    True, "ERA*")
        # Neither starter resolved a FIP or ERA from any source — the single
        # largest game-level signal is unavailable. Log the ids/names we had so
        # the gap is observable (no id at all vs. an id that yielded no stats).
        log.info(
            "mlb_pitcher_adjustment: NULL — no FIP/ERA for either starter "
            "(subject id=%s name=%r; opponent id=%s name=%r)",
            sub_id, sub_name, opp_id, opp_name)
        return 0.0, False, None

    def _cap_pitcher(self, gap: float, weight: float = 1.0) -> float:
        return max(-self.MAX_PITCHER_ADJUSTMENT,
                   min(self.MAX_PITCHER_ADJUSTMENT,
                       gap * self.PITCHER_GAP_COEFF * weight))

    @staticmethod
    def _pitcher_fip(context, pitcher_name):
        """FIP for a named starter via the pybaseball normalizer, or None.
        Degrades cleanly when the source is absent/unhealthy or the name doesn't
        match (the normalizer never raises and reports the empty reason)."""
        pyb = (context.get("normalizers") or {}).get("pybaseball_source")
        if pyb is None or not pitcher_name:
            return None
        stats = pyb.get_pitcher_advanced(pitcher_name)
        record_consulted(context, stats.meta)
        if stats.meta.is_empty:
            return None
        return stats.extras.get("FIP")

    def _pitcher_ids_and_names(self, metadata, mlb_api, team_a, team_b, is_home):
        """(subject_id, opponent_id, subject_name, opponent_name). Prefers
        explicit metadata ids/names; otherwise reads the schedule by date + team
        ids. ``is_home`` is the AUTHORITATIVE home/away (schedule-validated, not
        the raw ticker order) so the subject's starter is picked correctly. Any
        field may be None."""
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
            if is_home:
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
        pyb = (context.get("normalizers") or {}).get("pybaseball_source")
        if pyb is None:
            return 0.0, None
        ctx = team_context((home_team or {}).get("team_id"))
        factors = pyb.get_park_factors() or {}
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
        norm = (context.get("normalizers") or {}).get("open_meteo")
        if norm is None:
            return 0.0, {}
        ctx = team_context((home_team or {}).get("team_id"))
        if not ctx:
            return 0.0, {}
        is_outdoor = not ctx.get("is_dome")
        when = metadata.get("game_datetime") or metadata.get("game_date")
        snap = norm.get_game_weather(ctx.get("stadium_lat"),
                                     ctx.get("stadium_lng"), when,
                                     is_outdoor=is_outdoor)
        record_consulted(context, snap.meta)
        # A dome (is_outdoor_relevant=False) or any empty forecast → no nudge.
        if snap.meta.is_empty or not snap.is_outdoor_relevant:
            return 0.0, {}

        adj = 0.0
        info: dict = {"stadium": ctx.get("stadium"),
                      "temperature_f": snap.temperature_f,
                      "wind_speed_mph": snap.wind_speed_mph,
                      "wind_direction_deg": snap.wind_direction_deg}

        # Direction of the subject's run-scoring / run-prevention edge.
        off_sign = self._team_edge_sign(stats_a.points_scored,
                                        stats_a.games_played,
                                        stats_b.points_scored,
                                        stats_b.games_played)
        # Lower runs allowed per game = better run prevention → positive sign for
        # the subject means subject prevents runs better.
        def_sign = -self._team_edge_sign(stats_a.points_allowed,
                                         stats_a.games_played,
                                         stats_b.points_allowed,
                                         stats_b.games_played)

        wind = snap.wind_speed_mph
        if (wind is not None and wind >= self.WIND_OUT_MIN_MPH
                and self._wind_blowing_out(snap.wind_direction_deg)):
            adj += off_sign * self.WIND_OUT_ADJUSTMENT
            info["wind_blowing_out"] = True

        temp = snap.temperature_f
        if temp is not None and temp < self.COLD_THRESHOLD_F:
            adj += def_sign * self.COLD_ADJUSTMENT
            info["cold"] = True

        rain = snap.precipitation_probability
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
                "team_a_strength": stats_a.points_scored is not None,
                "team_b_strength": stats_b.points_scored is not None,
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
