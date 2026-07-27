"""MLB player total-bases prop quant model (Kalshi KXMLBTB, "Player: N+").

Single responsibility: estimate P(a specific batter records >= N total bases in a
game). Total bases = 1B + 2*2B + 3*3B + 4*HR. Models the count as Poisson over the
game's plate appearances: ``lambda = PA x TB_per_PA x pitcher_factor x platoon x
statcast_factor``, then ``P(X >= N)`` via the shared at-least semantics. The
batter's own season TB/PA is the real signal; the opposing starter, platoon, and
Statcast contact quality are optional matchup refinements that default to neutral.

Total bases is mildly over-dispersed vs a pure Poisson (one swing can add four),
so the Poisson tail runs systematically over-confident on the ``2+`` event; the
per-prop-type calibration track (thesis_calibration, with a widened cap for this
type) corrects that proven bias from settled outcomes. The probability floor is
kept small (not the 0.03 the fuller-support props use) so that when the SAME
distribution is read at several nested lines (``5+``, ``6+`` …), the higher line's
smaller tail stays strictly below the lower's rather than both flooring to an
identical value. Abstains when the line or the batter's TB rate can't be resolved.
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

MODEL_NAME = "mlb_player_total_bases_v1"
# A small floor (not the 0.03 the fuller-support props use): a genuine 5+/6+ TB
# tail is legitimately below 0.03, and flooring distinct tails to the same value
# both overstates the rare event and breaks monotonicity across nested lines.
_PROB_FLOOR = 0.002
_PROB_CEIL = 0.97
# When the batting-order slot is UNKNOWN (lineup not posted), assume a
# conservative bottom-of-order PA rather than a mid-order one — so a total-bases
# over isn't overstated for a hitter who might be batting 8th. Once the lineup
# posts, the real slot's PA (4.8 leadoff … 3.9 ninth) supersedes this. Total bases
# only: HR/hits are well-calibrated at the neutral default, so they keep it.
DEFAULT_PA_PER_GAME = 3.9


class MLBPlayerTotalBasesModel(QuantModel):
    @property
    def model_name(self) -> str:
        return MODEL_NAME

    @property
    def market_type(self) -> str:
        return "player_total_bases"

    @property
    def required_features(self) -> list[str]:
        return ["player_tb_rate", "threshold"]

    @property
    def optional_features(self) -> list[str]:
        return ["opposing_pitcher", "platoon", "statcast", "rolling_form"]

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

        tb_rate, _hrr_rate, _pa, resolved_id = knowledge.batter_counting_profile(
            player, mlb_id=metadata.get("subject_player_id"),
            team_id=metadata.get("subject_player_team_id"))
        if tb_rate is None or tb_rate <= 0:
            log.info("mlb_player_total_bases: abstaining on %s — no TB rate "
                     "for %r", market.market_id, player)
            return None

        w_roll = blend_weight_for(context, self.market_type)
        if metadata.get("rolling_tb_rate") is not None:
            tb_rate = blend_rate(tb_rate, metadata.get("rolling_tb_rate"), w_roll)

        # Total bases keeps its own, deliberately LOWER assumption (see the
        # constant above) so an over isn't overstated for an unknown slot.
        pa, pa_assumed = resolve_expected_pa(metadata, DEFAULT_PA_PER_GAME)
        pitcher_factor = _pitcher_factor(metadata)
        platoon = float(metadata.get("platoon_factor") or 1.0)
        # Expected-slugging lift: xSLG is expected total bases per AB — the natural
        # multiplier for this prop. Fall back to the hits factor, then neutral.
        statcast = float(metadata.get("statcast_tb_factor")
                         or metadata.get("statcast_hits_factor") or 1.0)
        pitch_mix = float(metadata.get("pitch_mix_hits_factor") or 1.0)
        # Park + weather move total bases too (extra-base hits especially), but
        # at roughly half the pull they have on home runs — singles barely care.
        env = _env_factor(metadata.get("park_factor")) \
            * _env_factor(metadata.get("weather_hr_factor"))
        lam = max(0.05, pa * tb_rate * pitcher_factor * platoon
                  * statcast * pitch_mix * env)
        line_mode = metadata.get("threshold_mode", "at_least")
        prob = prob_for_threshold(lam, float(threshold), line_mode)

        consensus_info = _consensus_blend(context, player, self.market_type)
        if consensus_info:
            w = consensus_info["weight"]
            prob = (1.0 - w) * prob + w * consensus_info["prob"]
        prob = max(_PROB_FLOOR, min(_PROB_CEIL, prob))
        prob, mh = blend_matchup(prob, metadata.get("matchup_history"))

        memory = context.get("memory")
        brier, n = (memory.get_model_calibration(
            "mlb", self.model_name, self.market_type) if memory else (None, 0))
        comps = compute_confidence(
            required_features_present={"player_tb_rate": True,
                                       "threshold": True},
            optional_features_present={
                "opposing_pitcher": pitcher_factor != 1.0,
                "platoon": platoon != 1.0,
                "statcast": statcast != 1.0,
                "pitch_mix": pitch_mix != 1.0,
                "lineup_pa": metadata.get("lineup_slot_pa") is not None,
                "rolling_form": metadata.get("rolling_tb_rate") is not None,
            },
            historical_brier=brier, settled_sample_size=n)

        return Prediction(
            niche="mlb", market_id=market.market_id, venue=market.venue,
            quant_prob=prob, model_name=self.model_name,
            confidence=comps.overall, confidence_components=comps.as_dict(),
            features={
                "market_type": self.market_type,
                "prop_target": (f"{player} {int(threshold)}+ total bases "
                                f"(YES = at least); model expects {lam:.2f} TB"),
                "subject_player": player,
                "player_id": resolved_id,
                "threshold": threshold,
                "tb_per_pa": round(tb_rate, 5),
                "expected_pa": round(pa, 2),
                # Visible when the lineup hadn't posted and the
                # league-typical count stood in (RULE 1 corollary 3).
                "expected_pa_assumed": pa_assumed,
                "pitcher_factor": round(pitcher_factor, 3),
                "platoon_factor": round(platoon, 3),
                "statcast_tb_factor": round(statcast, 3),
                "pitch_mix_hits_factor": round(pitch_mix, 3),
                "expected_total_bases": round(lam, 4),
                "opposing_pitcher_name": metadata.get("opposing_pitcher_name"),
                "matched_game_pk": metadata.get("matched_game_pk"),
                "matchup_history": mh,
            },
            rationale=(
                f"{player}: {tb_rate:.4f} TB/PA x {pa:.1f} PA "
                f"(pitcher x{pitcher_factor:.2f}, platoon x{platoon:.2f}) "
                f"= {lam:.3f} expected TB; P(>= {int(threshold)}) = {prob:.3f}"),
            data_as_of=time.time())

    def update_from_outcome(self, prediction_record, outcome_yes, context):
        feats = prediction_record.get("features") or {}
        record_prop_outcome(
            context.get("memory"), self.market_type,
            feats.get("subject_player"), feats, bool(outcome_yes),
            line=feats.get("threshold"), game_pk=feats.get("matched_game_pk"))


def _env_factor(value) -> float:
    """Park/weather as a HALF-strength total-bases multiplier: extra-base hits are
    park- and air-sensitive, but a single isn't, so a total-bases prop should feel
    only ~half the environment pull a home-run prop does. Normalizes through the
    shared park rule first."""
    from niches.mlb.park_factors import normalize_park_factor
    return 1.0 + (normalize_park_factor(value) - 1.0) * 0.5
