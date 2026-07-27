"""MLB pitcher strikeouts over/under prop quant model.

Single responsibility: estimate P(a named starting pitcher records > line
strikeouts in a game). Models strikeouts as Poisson over the start's innings:
``lambda = (K/9) x (expected_IP / 9) x opponent_factor x umpire_factor x
statcast_factor``, then ``P(X > line)``.

Enrichment layers supply expected IP (workload), rolling K/9, Statcast CSW%,
umpire zone tendency, and book consensus when available.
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
from niches.mlb.models.player_home_run import _consensus_blend
from niches.mlb.models.poisson import poisson_over, prob_for_threshold
from niches.mlb.player_knowledge import MLBPlayerKnowledge
from niches.mlb.calibration import blend_weight_for
from niches.mlb.rolling_form import blend_rate

log = logging.getLogger(__name__)

MODEL_NAME = "mlb_pitcher_strikeouts_v1"

# NB: there is deliberately no DEFAULT_IP_PER_START. A pitcher whose workload
# we don't know is not priced — see _expected_ip.
LEAGUE_BAT_K_PCT = 0.225
_MIN_OPP_FACTOR = 0.80
_MAX_OPP_FACTOR = 1.20
_MIN_IP = 3.5
_MAX_IP = 7.5


class MLBPitcherStrikeoutsModel(QuantModel):
    @property
    def model_name(self) -> str:
        return MODEL_NAME

    @property
    def market_type(self) -> str:
        return "player_strikeouts"

    @property
    def required_features(self) -> list[str]:
        return ["pitcher_k9", "threshold"]

    @property
    def optional_features(self) -> list[str]:
        return ["opp_team_k", "expected_ip", "consensus", "umpire",
                "statcast", "rolling_form"]

    def predict(self, market, metadata, context) -> Prediction | None:
        threshold = metadata.get("threshold")
        if threshold is None:
            return None
        pitcher = (metadata.get("subject_player_name")
                   or metadata.get("subject_player"))
        if not pitcher:
            return None
        knowledge = _knowledge(context)
        if knowledge is None:
            return None

        k9, ip_per_start, resolved_id = knowledge.pitcher_strikeout_profile(
            pitcher, mlb_id=metadata.get("subject_player_id"),
            team_id=metadata.get("subject_player_team_id"))
        if k9 is None or k9 <= 0:
            log.info("mlb_pitcher_strikeouts: abstaining on %s — no K/9 for %r",
                     market.market_id, pitcher)
            return None

        w_roll = blend_weight_for(context, self.market_type)
        if metadata.get("rolling_k9") is not None:
            k9 = blend_rate(k9, metadata.get("rolling_k9"), w_roll)

        statcast_k = metadata.get("statcast_k_factor") or 1.0
        pitch_mix_k = float(metadata.get("pitch_mix_k_factor") or 1.0)
        k9 = float(k9) * float(statcast_k) * pitch_mix_k

        expected_ip = _expected_ip(metadata, ip_per_start)
        if expected_ip is None:
            log.info("mlb_pitcher_strikeouts: abstaining on %s — no workload "
                     "for %r", market.market_id, pitcher)
            return None
        opp_factor = _opponent_factor(metadata)
        ump_factor = float(metadata.get("umpire_k_factor") or 1.0)
        lam = max(0.05, float(k9) * (expected_ip / 9.0) * opp_factor * ump_factor)
        line_mode = metadata.get("threshold_mode", "over")
        prob_over = prob_for_threshold(lam, float(threshold), line_mode)
        prob_over = max(0.03, min(0.97, prob_over))

        consensus_info = _consensus_blend(context, pitcher, "player_strikeouts")
        if consensus_info and abs(consensus_info.get("point", threshold)
                                  - float(threshold)) <= 0.5:
            w = consensus_info["weight"]
            prob_over = (1.0 - w) * prob_over + w * consensus_info["prob"]
        else:
            consensus_info = None

        prob_over, mh = blend_matchup(prob_over, metadata.get("matchup_history"))

        memory = context.get("memory")
        brier, n = (memory.get_model_calibration(
            "mlb", self.model_name, self.market_type) if memory else (None, 0))
        comps = compute_confidence(
            required_features_present={"pitcher_k9": True, "threshold": True},
            optional_features_present={
                "opp_team_k": opp_factor != 1.0,
                "expected_ip": metadata.get("expected_ip") is not None
                or ip_per_start is not None,
                "consensus": consensus_info is not None,
                "umpire": ump_factor != 1.0,
                "statcast": statcast_k != 1.0,
                "pitch_mix": pitch_mix_k != 1.0,
                "rolling_form": metadata.get("rolling_k9") is not None,
            },
            historical_brier=brier, settled_sample_size=n)

        return Prediction(
            niche="mlb", market_id=market.market_id, venue=market.venue,
            quant_prob=prob_over, model_name=self.model_name,
            confidence=comps.overall, confidence_components=comps.as_dict(),
            features={
                "market_type": self.market_type,
                "prop_target": (f"pitcher strikeouts O/U {threshold} "
                                f"(YES = over); model expects {lam:.2f} K"),
                "subject_player": pitcher,
                "player_id": resolved_id,
                "threshold": threshold,
                "pitcher_k9": round(float(k9), 3),
                "expected_ip": round(expected_ip, 2),
                "opp_team_k_pct": metadata.get("opp_team_k_pct"),
                "opp_factor": round(opp_factor, 3),
                "umpire_k_factor": round(ump_factor, 3),
                "statcast_k_factor": round(statcast_k, 3),
                "pitch_mix_k_factor": round(pitch_mix_k, 3),
                "rolling_k9": metadata.get("rolling_k9"),
                "home_plate_umpire": metadata.get("home_plate_umpire"),
                "lineup_confirmed": metadata.get("lineup_confirmed"),
                "expected_strikeouts": round(lam, 3),
                "opponent_team_id": metadata.get("opponent_team_id"),
                "matched_game_pk": metadata.get("matched_game_pk"),
                "matchup_history": mh,
                "recent_line_rate": metadata.get("recent_line_rate"),
                "opp_injuries_out": metadata.get("opp_injuries_out"),
                "opp_out_names": metadata.get("opp_out_names"),
                "consensus_prob_over": (consensus_info["prob"]
                                        if consensus_info else None),
            },
            rationale=(
                f"{pitcher}: {float(k9):.2f} K/9 x {expected_ip:.1f} IP "
                f"(opp x{opp_factor:.2f}, ump x{ump_factor:.2f}) "
                f"= {lam:.2f} expected K; P(> {threshold}) = {prob_over:.3f}"),
            data_as_of=time.time())

    def update_from_outcome(self, prediction_record, outcome_yes, context):
        feats = prediction_record.get("features") or {}
        record_prop_outcome(
            context.get("memory"), self.market_type,
            feats.get("subject_player"), feats, bool(outcome_yes),
            line=feats.get("threshold"), game_pk=feats.get("matched_game_pk"))


def _knowledge(context):
    memory = context.get("memory")
    repo = getattr(memory, "mlb_players", None) if memory else None
    if repo is None:
        return None
    return MLBPlayerKnowledge(repo, context.get("mlb_stats_api"))


def _expected_ip(metadata, ip_per_start) -> float | None:
    """Tonight's projected innings, or None when we have no workload for this
    pitcher at all.

    This used to substitute a league-typical 5.3, which put a specific claim
    about a named man's outing straight into the projection — a swingman who
    goes three and an ace who goes seven priced identically. The sibling
    ``pitcher_outs`` model has always abstained on exactly this input; the two
    now agree (CLAUDE.md RULE 1)."""
    raw = metadata.get("expected_ip")
    if raw is None:
        raw = ip_per_start
    if raw is None:
        return None
    try:
        ip = float(raw)
    except (TypeError, ValueError):
        return None
    return max(_MIN_IP, min(_MAX_IP, ip))


def _opponent_factor(metadata) -> float:
    k_pct = metadata.get("opp_team_k_pct")
    try:
        k_pct = float(k_pct)
    except (TypeError, ValueError):
        return 1.0
    if k_pct <= 0:
        return 1.0
    return max(_MIN_OPP_FACTOR, min(_MAX_OPP_FACTOR, k_pct / LEAGUE_BAT_K_PCT))
