"""MLB batter walks prop quant model ("Player: over N walks").

Single responsibility: estimate P(a specific batter draws > line walks in a
game). Models the count as Poisson over ``expected PA x BB-per-PA``, where the
per-PA rate is the batter's own plate discipline (season BB/PA, the dominant
signal) blended toward the dense PA-level pair history when THIS pitcher has
faced THIS batter many times (the walk_matchup enrichment), then scaled by the
opposing starter's command (BB/9 vs league). The shared outcome-level matchup
blend and a bookmaker consensus, when present, refine further — the same shape
as the other batter models. Abstains when the batter's walk rate can't be
resolved on a meaningful sample (a rate invented from 10 PA is noise).
"""

from __future__ import annotations

import logging
import time

from engine.confidence import compute_confidence
from engine.prediction import Prediction
from niches.base import QuantModel
from niches.mlb.matchup_history import blend as blend_matchup
from niches.mlb.matchup_history import record_prop_outcome
from niches.mlb.models.player_home_run import _consensus_blend, _knowledge
from niches.mlb.models.poisson import prob_for_threshold
from niches.mlb.expected_pa import resolve as resolve_expected_pa

log = logging.getLogger(__name__)

MODEL_NAME = "mlb_player_walks_v1"

# Expected PA (and whether it was assumed) comes from one place:
# niches/mlb/expected_pa.py
# League references: batters walk in ~8.2% of PA; starters walk ~3.1 per 9.
_LEAGUE_BB9 = 3.1
# Below this season PA the BB rate is noise — abstain rather than guess.
_MIN_SEASON_PA = 60
# PA-level pair shrinkage: with k=25, ~25 career PA vs the starter pulls the
# rate halfway to the pair history — deliberately slower than the game-level
# matchup blend (k=12) because single PAs carry less signal than settled games.
_PAIR_SHRINK_K = 25.0
_LINE_MATCH_TOLERANCE = 0.5


class MLBPlayerWalksModel(QuantModel):
    @property
    def model_name(self) -> str:
        return MODEL_NAME

    @property
    def market_type(self) -> str:
        return "player_walks"

    @property
    def required_features(self) -> list[str]:
        return ["player_bb_rate", "threshold"]

    @property
    def optional_features(self) -> list[str]:
        return ["opposing_pitcher", "pair_history", "consensus", "lineup_pa"]

    # ------------------------------------------------------------------
    def predict(self, market, metadata, context) -> Prediction | None:
        threshold = metadata.get("threshold")
        player = (metadata.get("subject_player_name")
                  or metadata.get("subject_player"))
        if threshold is None or not player:
            return None
        bb_rate, resolved_id = _bb_rate(player, metadata, context)
        if bb_rate is None:
            log.info("mlb_player_walks: abstaining on %s — no reliable BB "
                     "rate for %r", market.market_id, player)
            return None

        # Dense PA-level pair history: shrink the batter's own rate toward how
        # THIS pitcher has actually treated him, weight growing with career PA.
        pair_pa = metadata.get("walk_pair_pa") or 0
        pair_rate = metadata.get("walk_pair_bb_rate")
        pair_weight = 0.0
        if pair_rate is not None and pair_pa > 0:
            pair_weight = pair_pa / (pair_pa + _PAIR_SHRINK_K)
            bb_rate = (1.0 - pair_weight) * bb_rate \
                + pair_weight * float(pair_rate)

        # Opposing starter command: a wild arm walks everyone a bit more.
        opp_bb9 = metadata.get("opp_pitcher_bb9")
        pitcher_factor = 1.0
        if opp_bb9 is not None:
            pitcher_factor = max(0.6, min(1.5, float(opp_bb9) / _LEAGUE_BB9))

        pa, pa_assumed = resolve_expected_pa(metadata)
        lam = max(0.02, pa * bb_rate * pitcher_factor)
        line_mode = metadata.get("threshold_mode", "over")
        prob = prob_for_threshold(lam, float(threshold), line_mode)

        consensus_info = _consensus_blend(context, player, self.market_type)
        if consensus_info and abs(consensus_info.get("point", threshold)
                                  - float(threshold)) <= _LINE_MATCH_TOLERANCE:
            w = consensus_info["weight"]
            prob = (1.0 - w) * prob + w * consensus_info["prob"]
        else:
            consensus_info = None
        prob = max(0.03, min(0.92, prob))
        # Shrink toward the settled prop record vs THIS starter, if any (the
        # shared outcome-level blend every batter prop uses).
        prob, mh = blend_matchup(prob, metadata.get("matchup_history"))

        memory = context.get("memory")
        brier, n = (memory.get_model_calibration(
            "mlb", self.model_name, self.market_type) if memory else (None, 0))
        comps = compute_confidence(
            required_features_present={"player_bb_rate": True,
                                       "threshold": True},
            optional_features_present={
                "opposing_pitcher": opp_bb9 is not None,
                "pair_history": pair_pa > 0,
                "consensus": consensus_info is not None,
                "lineup_pa": metadata.get("lineup_slot_pa") is not None,
            },
            historical_brier=brier, settled_sample_size=n)

        rationale = (f"{player}: {bb_rate:.4f} BB/PA x {pa:.1f} PA "
                     f"(pitcher x{pitcher_factor:.2f}) = {lam:.3f} expected "
                     f"walks; P(> {threshold}) = {prob:.3f}")
        # The differentiated pair insight rides the rationale so the card and
        # ledger carry it verbatim.
        if metadata.get("pitches_around_note"):
            rationale += f"; {metadata['pitches_around_note']}"
        return Prediction(
            niche="mlb", market_id=market.market_id, venue=market.venue,
            quant_prob=prob, model_name=self.model_name,
            confidence=comps.overall, confidence_components=comps.as_dict(),
            features={
                "market_type": self.market_type,
                "prop_target": (f"{player} walks O/U {threshold} (YES = over);"
                                f" model expects {lam:.2f} BB"),
                "subject_player": player,
                "player_id": resolved_id,
                "threshold": threshold,
                "bb_per_pa": round(bb_rate, 5),
                "expected_pa": round(pa, 2),
                # Visible when the lineup hadn't posted and the
                # league-typical count stood in (RULE 1 corollary 3).
                "expected_pa_assumed": pa_assumed,
                "opp_pitcher_bb9": opp_bb9,
                "pitcher_factor": round(pitcher_factor, 3),
                "walk_pair_pa": pair_pa or None,
                "walk_pair_bb_rate": pair_rate,
                "walk_pair_weight": round(pair_weight, 3) if pair_weight
                else None,
                "pitches_around_flag": metadata.get("pitches_around_flag"),
                "expected_walks": round(lam, 4),
                # Opponent identity (persisted so settlement records the pair)
                # + the settled head-to-head record that nudged this estimate.
                "opposing_pitcher_name": metadata.get("opposing_pitcher_name"),
                "matched_game_pk": metadata.get("matched_game_pk"),
                "matchup_history": mh,
            },
            rationale=rationale,
            data_as_of=time.time())

    def update_from_outcome(self, prediction_record, outcome_yes, context):
        """Record this settled prop against the pair (batter vs the opposing
        starter) so the walks-vs-pitcher history sharpens over time."""
        feats = prediction_record.get("features") or {}
        record_prop_outcome(
            context.get("memory"), self.market_type,
            feats.get("subject_player"), feats, bool(outcome_yes),
            line=feats.get("threshold"), game_pk=feats.get("matched_game_pk"))


def _bb_rate(player, metadata, context):
    """``(bb_per_pa, resolved_id)`` from the batter's season line, or
    ``(None, id)`` when the sample is too thin to trust."""
    know = _knowledge(context)
    api = context.get("mlb_stats_api")
    if know is None or api is None \
            or not hasattr(api, "get_batter_season_stats"):
        return None, metadata.get("subject_player_id")
    rid = know.resolve_id(player, mlb_id=metadata.get("subject_player_id"),
                          team_id=metadata.get("subject_player_team_id"))
    if rid is None:
        return None, None
    season = api.get_batter_season_stats(rid) or {}
    bb, pa = season.get("BB"), season.get("PA")
    if bb is None or not pa or pa < _MIN_SEASON_PA:
        return None, rid
    return float(bb) / float(pa), rid
