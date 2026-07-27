"""MLB player hits+runs+RBIs prop quant model (Kalshi KXMLBHRR, "Player: N+").

Single responsibility: estimate P(a specific batter's hits + runs + RBIs combined
is >= N in a game). Models the combined count as Poisson over the game's plate
appearances: ``lambda = PA x HRR_per_PA x pitcher_factor x platoon``, then
``P(X >= N)`` via the shared at-least semantics. The batter's own season
(H+R+RBI)/PA is the real signal; the opposing starter and platoon are optional
matchup refinements defaulting to neutral.

H+R+RBI sums three correlated counting stats (a single drives in the run AND is a
hit), so a pure Poisson under-states variance somewhat — a calibrated-enough v1,
with the per-prop-type calibration track correcting systematic bias. Abstains
when the line or the batter's combined rate can't be resolved.
"""

from __future__ import annotations

import logging
import time

from engine.confidence import compute_confidence
from engine.prediction import Prediction
from niches.base import QuantModel
from niches.mlb.calibration import blend_weight_for
from niches.mlb.matchup_history import blend as blend_matchup
from niches.mlb.matchup_history import record_prop_outcome
from niches.mlb.models.player_home_run import (_consensus_blend, _knowledge,
                                               _pitcher_factor)
from niches.mlb.models.poisson import prob_for_threshold
from niches.mlb.rolling_form import blend_rate
from niches.mlb.expected_pa import resolve as resolve_expected_pa

log = logging.getLogger(__name__)

MODEL_NAME = "mlb_player_hits_runs_rbis_v1"
# Expected PA (and whether it was assumed) comes from one place:
# niches/mlb/expected_pa.py


class MLBPlayerHitsRunsRBIsModel(QuantModel):
    @property
    def model_name(self) -> str:
        return MODEL_NAME

    @property
    def market_type(self) -> str:
        return "player_hits_runs_rbis"

    @property
    def required_features(self) -> list[str]:
        return ["player_hrr_rate", "threshold"]

    @property
    def optional_features(self) -> list[str]:
        return ["opposing_pitcher", "platoon", "rolling_form"]

    def predict(self, market, metadata, context) -> Prediction | None:
        threshold = metadata.get("threshold")
        if threshold is None:
            return None
        player = (metadata.get("subject_player_name")
                  or metadata.get("subject_player"))
        if not player:
            return None
        knowledge = _knowledge(context)
        if knowledge is None:
            return None

        _tb_rate, hrr_rate, _pa, resolved_id = knowledge.batter_counting_profile(
            player, mlb_id=metadata.get("subject_player_id"),
            team_id=metadata.get("subject_player_team_id"))
        if hrr_rate is None or hrr_rate <= 0:
            log.info("mlb_player_hits_runs_rbis: abstaining on %s — no H+R+RBI "
                     "rate for %r", market.market_id, player)
            return None

        w_roll = blend_weight_for(context, self.market_type)
        if metadata.get("rolling_hrr_rate") is not None:
            hrr_rate = blend_rate(hrr_rate, metadata.get("rolling_hrr_rate"),
                                  w_roll)

        pa, pa_assumed = resolve_expected_pa(metadata)
        pitcher_factor = _pitcher_factor(metadata)
        platoon = float(metadata.get("platoon_factor") or 1.0)
        statcast = float(metadata.get("statcast_hits_factor") or 1.0)
        lam = max(0.05, pa * hrr_rate * pitcher_factor * platoon * statcast)
        line_mode = metadata.get("threshold_mode", "at_least")
        prob = prob_for_threshold(lam, float(threshold), line_mode)

        consensus_info = _consensus_blend(context, player, self.market_type)
        if consensus_info:
            w = consensus_info["weight"]
            prob = (1.0 - w) * prob + w * consensus_info["prob"]
        prob = max(0.03, min(0.97, prob))
        prob, mh = blend_matchup(prob, metadata.get("matchup_history"))

        memory = context.get("memory")
        brier, n = (memory.get_model_calibration(
            "mlb", self.model_name, self.market_type) if memory else (None, 0))
        comps = compute_confidence(
            required_features_present={"player_hrr_rate": True,
                                       "threshold": True},
            optional_features_present={
                "opposing_pitcher": pitcher_factor != 1.0,
                "platoon": platoon != 1.0,
                "statcast": statcast != 1.0,
                "lineup_pa": metadata.get("lineup_slot_pa") is not None,
                "rolling_form": metadata.get("rolling_hrr_rate") is not None,
            },
            historical_brier=brier, settled_sample_size=n)

        return Prediction(
            niche="mlb", market_id=market.market_id, venue=market.venue,
            quant_prob=prob, model_name=self.model_name,
            confidence=comps.overall, confidence_components=comps.as_dict(),
            features={
                "market_type": self.market_type,
                "prop_target": (f"{player} {int(threshold)}+ hits+runs+RBIs "
                                f"(YES = at least); model expects {lam:.2f}"),
                "subject_player": player,
                "player_id": resolved_id,
                "threshold": threshold,
                "hrr_per_pa": round(hrr_rate, 5),
                "expected_pa": round(pa, 2),
                # Visible when the lineup hadn't posted and the
                # league-typical count stood in (RULE 1 corollary 3).
                "expected_pa_assumed": pa_assumed,
                "pitcher_factor": round(pitcher_factor, 3),
                "platoon_factor": round(platoon, 3),
                "statcast_hits_factor": round(statcast, 3),
                "expected_hits_runs_rbis": round(lam, 4),
                "opposing_pitcher_name": metadata.get("opposing_pitcher_name"),
                "matched_game_pk": metadata.get("matched_game_pk"),
                "matchup_history": mh,
            },
            rationale=(
                f"{player}: {hrr_rate:.4f} (H+R+RBI)/PA x {pa:.1f} PA "
                f"(pitcher x{pitcher_factor:.2f}) = {lam:.3f} expected; "
                f"P(>= {int(threshold)}) = {prob:.3f}"),
            data_as_of=time.time())

    def update_from_outcome(self, prediction_record, outcome_yes, context):
        feats = prediction_record.get("features") or {}
        record_prop_outcome(
            context.get("memory"), self.market_type,
            feats.get("subject_player"), feats, bool(outcome_yes),
            line=feats.get("threshold"), game_pk=feats.get("matched_game_pk"))
