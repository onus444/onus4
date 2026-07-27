"""MLB player hits over/under prop quant model.

Single responsibility: estimate P(a specific batter records > line hits in a
game). Models the batter's hits as Poisson over the game's plate appearances:
``lambda = PA x H_per_PA x pitcher_factor``, then the over-probability is
``P(X > line)``. The batter's own season H/PA is the real signal; the opposing
starter is an optional matchup refinement defaulting to neutral. An optional
bookmaker-consensus prior (event-odds) anchors the estimate at a matching line.
Abstains when the line or the batter's hit rate can't be resolved.
"""

from __future__ import annotations

import logging
import time

from config import cfg_get
from engine.confidence import compute_confidence
from engine.prediction import Prediction
from niches.base import QuantModel
from niches.mlb.matchup_history import blend as blend_matchup
from niches.mlb.matchup_history import record_prop_outcome
from niches.mlb.models.player_home_run import (_consensus_blend, _knowledge,
                                               _pitcher_factor)
from niches.mlb.models.poisson import prob_for_threshold
from niches.mlb.calibration import blend_weight_for
from niches.mlb.rolling_form import blend_rate
from niches.mlb.expected_pa import resolve as resolve_expected_pa

log = logging.getLogger(__name__)

MODEL_NAME = "mlb_player_hits_v1"

# Expected PA (and whether it was assumed) comes from one place:
# niches/mlb/expected_pa.py
_LINE_MATCH_TOLERANCE = 0.5


class MLBPlayerHitsModel(QuantModel):
    @property
    def model_name(self) -> str:
        return MODEL_NAME

    @property
    def market_type(self) -> str:
        return "player_hits"

    @property
    def required_features(self) -> list[str]:
        return ["player_hit_rate", "threshold"]

    @property
    def optional_features(self) -> list[str]:
        return ["opposing_pitcher", "consensus"]

    # ------------------------------------------------------------------
    def predict(self, market, metadata, context) -> Prediction | None:
        threshold = metadata.get("threshold")
        if threshold is None:
            return None  # no line, no over/under
        player = (metadata.get("subject_player_name")
                  or metadata.get("subject_player"))
        if not player:
            return None
        knowledge = _knowledge(context)
        if knowledge is None:
            return None

        _hr_rate, hit_rate, resolved_id = knowledge.batter_rates(
            player, mlb_id=metadata.get("subject_player_id"),
            team_id=metadata.get("subject_player_team_id"))
        if hit_rate is None or hit_rate <= 0:
            log.info("mlb_player_hits: abstaining on %s — no hit rate for %r",
                     market.market_id, player)
            return None

        w_roll = blend_weight_for(context, self.market_type)
        if metadata.get("rolling_hit_rate") is not None:
            hit_rate = blend_rate(hit_rate, metadata.get("rolling_hit_rate"), w_roll)

        pa, pa_assumed = resolve_expected_pa(metadata)
        pitcher_factor = _pitcher_factor(metadata)
        platoon = float(metadata.get("platoon_factor") or 1.0)
        statcast_hits = float(metadata.get("statcast_hits_factor") or 1.0)
        ump_hits = float(metadata.get("umpire_hits_factor") or 1.0)
        pitch_mix_hits = float(metadata.get("pitch_mix_hits_factor") or 1.0)
        lam = max(0.05, pa * hit_rate * pitcher_factor * platoon
                  * statcast_hits * ump_hits * pitch_mix_hits)
        line_mode = metadata.get("threshold_mode", "over")
        prob_over = prob_for_threshold(lam, float(threshold), line_mode)

        consensus_info = _consensus_blend(context, player, "player_hits")
        if consensus_info and abs(consensus_info.get("point", threshold)
                                  - float(threshold)) <= _LINE_MATCH_TOLERANCE:
            w = consensus_info["weight"]
            prob_over = (1.0 - w) * prob_over + w * consensus_info["prob"]
        else:
            consensus_info = None
        prob_over = max(0.05, min(0.95, prob_over))
        # Shrink toward this batter's empirical over-rate vs THIS starter, if any.
        prob_over, mh = blend_matchup(prob_over, metadata.get("matchup_history"))

        memory = context.get("memory")
        brier, n = (memory.get_model_calibration(
            "mlb", self.model_name, self.market_type) if memory else (None, 0))
        comps = compute_confidence(
            required_features_present={"player_hit_rate": True,
                                       "threshold": True},
            optional_features_present={
                "opposing_pitcher": pitcher_factor != 1.0,
                "consensus": consensus_info is not None,
                "platoon": platoon != 1.0,
                "statcast": statcast_hits != 1.0,
                "umpire": ump_hits != 1.0,
                "pitch_mix": pitch_mix_hits != 1.0,
                "lineup_pa": metadata.get("lineup_slot_pa") is not None,
                "rolling_form": metadata.get("rolling_hit_rate") is not None,
            },
            historical_brier=brier, settled_sample_size=n)

        return Prediction(
            niche="mlb", market_id=market.market_id, venue=market.venue,
            quant_prob=prob_over, model_name=self.model_name,
            confidence=comps.overall, confidence_components=comps.as_dict(),
            features={
                "market_type": self.market_type,
                "prop_target": (f"{player} hits O/U {threshold} (YES = over); "
                                f"model expects {lam:.2f} hits"),
                "subject_player": player,
                "player_id": resolved_id,
                "threshold": threshold,
                "hits_per_pa": round(hit_rate, 5),
                "expected_pa": round(pa, 2),
                # Visible when the lineup hadn't posted and the
                # league-typical count stood in (RULE 1 corollary 3).
                "expected_pa_assumed": pa_assumed,
                "pitcher_factor": round(pitcher_factor, 3),
                "platoon_factor": round(platoon, 3),
                "statcast_hits_factor": round(statcast_hits, 3),
                "umpire_hits_factor": round(ump_hits, 3),
                "pitch_mix_hits_factor": round(pitch_mix_hits, 3),
                "expected_hits": round(lam, 4),
                "consensus_prob_over": (consensus_info["prob"]
                                        if consensus_info else None),
                "consensus_weight": (consensus_info["weight"]
                                     if consensus_info else None),
                # Opponent identity (persisted so settlement records the pair) +
                # the head-to-head record that nudged this estimate.
                "opposing_pitcher_name": metadata.get("opposing_pitcher_name"),
                "matched_game_pk": metadata.get("matched_game_pk"),
                "matchup_history": mh,
            },
            rationale=(
                f"{player}: {hit_rate:.4f} H/PA x {pa:.1f} PA "
                f"(pitcher x{pitcher_factor:.2f}) = {lam:.3f} expected hits; "
                f"Poisson P(> {threshold}) = {prob_over:.3f}"),
            data_as_of=time.time())

    def update_from_outcome(self, prediction_record, outcome_yes, context):
        """Record this settled prop against the pair (batter vs the opposing
        starter) so the hits-vs-pitcher history sharpens over time."""
        feats = prediction_record.get("features") or {}
        record_prop_outcome(
            context.get("memory"), self.market_type,
            feats.get("subject_player"), feats, bool(outcome_yes),
            line=feats.get("threshold"), game_pk=feats.get("matched_game_pk"))
