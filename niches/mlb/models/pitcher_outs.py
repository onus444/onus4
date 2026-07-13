"""MLB pitcher outs-recorded over/under prop quant model.

Single responsibility: estimate P(a named starting pitcher records > line OUTS in
a game). Outs recorded = 3 x innings pitched, so this reuses the exact pitcher
substrate the strikeout model does (workload / expected IP), but prices the tail
with a distribution that matches how outs actually behave — which is NOT Poisson.

Why not Poisson (the strikeout model's tail): strikeouts accrue as roughly
independent per-batter trials, so a Poisson tail is honest. Outs do not — a
start's length is decided by the manager's hook, so the outs distribution is a
tight lump around the pitcher's typical length (the ~1-inning-wide "normal
outing") plus a fat LEFT tail of early exits / blow-ups, and a soft ceiling on
the right (managers rarely let a starter past ~7-8 innings). A Poisson(3 x IP)
would overstate deep outings and ignore the blow-up games — exactly the tail the
bet lives on. We instead price outs as a two-component mixture: a normal outing
centered on the expected length, plus a short-start component for the early-exit
mass. That thins the right tail (vs Poisson) and fattens the left, honestly.

Enrichment: expected IP (workload) is the one driver. Opponent K% — which the
strikeout model uses — deliberately does NOT enter here: a high-whiff matchup
changes HOW outs are recorded, not how many a starter is left in to record.
"""

from __future__ import annotations

import logging
import math
import time

from engine.confidence import compute_confidence
from engine.prediction import Prediction
from niches.base import QuantModel
from niches.mlb.matchup_history import blend as blend_matchup
from niches.mlb.matchup_history import record_prop_outcome
from niches.mlb.models.player_home_run import _consensus_blend
from niches.mlb.player_knowledge import MLBPlayerKnowledge

log = logging.getLogger(__name__)

MODEL_NAME = "mlb_pitcher_outs_v1"

DEFAULT_IP_PER_START = 5.3
_MIN_IP = 3.5
_MAX_IP = 7.5

# Tail-shape constants (outs, not innings). Kept here, named, so the distribution
# is one editable place — the model's whole "genuine improvement" over a Poisson.
#   * NORMAL_SD — spread of a NORMAL outing, ~1 inning (3 outs) of start-to-start
#     length variance. Tighter than a Poisson(mean~18) sd (~4.2), which is the
#     point: it thins the unrealistic deep-outing right tail.
#   * SHORT_START_PROB / SHORT_START_OUTS / SHORT_START_SD — the early-exit /
#     blow-up component: a modest chance the start ends around 3 innings (9 outs),
#     which is what fattens the LEFT tail a single normal (or a Poisson) misses.
_NORMAL_SD = 3.0
_SHORT_START_PROB = 0.16
_SHORT_START_OUTS = 9.0
_SHORT_START_SD = 3.0


class MLBPitcherOutsModel(QuantModel):
    @property
    def model_name(self) -> str:
        return MODEL_NAME

    @property
    def market_type(self) -> str:
        return "player_pitcher_outs"

    @property
    def required_features(self) -> list[str]:
        return ["expected_ip", "threshold"]

    @property
    def optional_features(self) -> list[str]:
        return ["consensus", "rolling_form"]

    def predict(self, market, metadata, context) -> Prediction | None:
        threshold = metadata.get("threshold")
        if threshold is None:
            return None
        pitcher = (metadata.get("subject_player_name")
                   or metadata.get("subject_player"))
        if not pitcher:
            return None

        # expected_ip is stamped by the pitcher thesis; fall back to the workload
        # profile (season IP / starts) so the model can still price a starter the
        # book lists but the thesis didn't pre-resolve. No workload at all -> None
        # expected length -> abstain (never guess a start's length).
        ip_per_start, resolved_id = _workload(context, pitcher, metadata)
        expected_ip = _expected_ip(metadata, ip_per_start)
        if expected_ip is None:
            log.info("mlb_pitcher_outs: abstaining on %s — no workload for %r",
                     market.market_id, pitcher)
            return None
        expected_outs = 3.0 * expected_ip

        line_mode = metadata.get("threshold_mode", "over")
        prob_over = _prob_over_outs(expected_outs, float(threshold), line_mode)
        prob_over = max(0.03, min(0.97, prob_over))

        consensus_info = _consensus_blend(context, pitcher, self.market_type)
        if consensus_info and abs(consensus_info.get("point", threshold)
                                  - float(threshold)) <= 1.0:
            w = consensus_info["weight"]
            prob_over = (1.0 - w) * prob_over + w * consensus_info["prob"]
        else:
            consensus_info = None

        prob_over, mh = blend_matchup(prob_over, metadata.get("matchup_history"))

        memory = context.get("memory")
        brier, n = (memory.get_model_calibration(
            "mlb", self.model_name, self.market_type) if memory else (None, 0))
        comps = compute_confidence(
            required_features_present={"expected_ip": True, "threshold": True},
            optional_features_present={
                "workload": metadata.get("expected_ip") is not None
                or ip_per_start is not None,
                "consensus": consensus_info is not None,
            },
            historical_brier=brier, settled_sample_size=n)

        return Prediction(
            niche="mlb", market_id=market.market_id, venue=market.venue,
            quant_prob=prob_over, model_name=self.model_name,
            confidence=comps.overall, confidence_components=comps.as_dict(),
            features={
                "market_type": self.market_type,
                "prop_target": (f"pitcher outs O/U {threshold} (YES = over); "
                                f"model expects {expected_outs:.1f} outs"),
                "subject_player": pitcher,
                "player_id": resolved_id,
                "threshold": threshold,
                "expected_ip": round(expected_ip, 2),
                "expected_outs": round(expected_outs, 2),
                "lineup_confirmed": metadata.get("lineup_confirmed"),
                "opponent_team_id": metadata.get("opponent_team_id"),
                "matched_game_pk": metadata.get("matched_game_pk"),
                "matchup_history": mh,
                "recent_line_rate": metadata.get("recent_line_rate"),
                "consensus_prob_over": (consensus_info["prob"]
                                        if consensus_info else None),
            },
            rationale=(
                f"{pitcher}: {expected_ip:.1f} expected IP = {expected_outs:.1f} "
                f"expected outs (hook-aware tail); P(> {threshold}) = "
                f"{prob_over:.3f}"),
            data_as_of=time.time())

    def update_from_outcome(self, prediction_record, outcome_yes, context):
        feats = prediction_record.get("features") or {}
        record_prop_outcome(
            context.get("memory"), self.market_type,
            feats.get("subject_player"), feats, bool(outcome_yes),
            line=feats.get("threshold"), game_pk=feats.get("matched_game_pk"))


def _prob_over_outs(expected_outs: float, line: float, mode: str) -> float:
    """P(outs > line) under the hook-aware two-component mixture. ``mode='over'``
    uses the half-line as the survival point directly (a 16.5 line settles YES on
    17+); ``at_least`` (an N+ quote) is P(outs >= N) = P(outs > N-0.5)."""
    point = float(line) - 0.5 if str(mode) == "at_least" else float(line)
    normal = _normal_sf(point, expected_outs, _NORMAL_SD)
    short = _normal_sf(point, _SHORT_START_OUTS, _SHORT_START_SD)
    return ((1.0 - _SHORT_START_PROB) * normal) + (_SHORT_START_PROB * short)


def _normal_sf(x: float, mean: float, sd: float) -> float:
    """P(X > x) for X ~ Normal(mean, sd) via the error function (stdlib only)."""
    if sd <= 0:
        return 1.0 if mean > x else 0.0
    return 0.5 * math.erfc((x - mean) / (sd * math.sqrt(2.0)))


def _workload(context, pitcher, metadata):
    """``(ip_per_start, resolved_id)`` from the workload profile, or ``(None, id)``
    when it can't be resolved — the model then leans on the thesis-stamped
    expected_ip, or abstains if that's absent too."""
    knowledge = _knowledge(context)
    if knowledge is None:
        return None, metadata.get("subject_player_id")
    _k9, ip_per_start, resolved_id = knowledge.pitcher_strikeout_profile(
        pitcher, mlb_id=metadata.get("subject_player_id"),
        team_id=metadata.get("subject_player_team_id"))
    return ip_per_start, resolved_id


def _knowledge(context):
    memory = context.get("memory")
    repo = getattr(memory, "mlb_players", None) if memory else None
    if repo is None:
        return None
    return MLBPlayerKnowledge(repo, context.get("mlb_stats_api"))


def _expected_ip(metadata, ip_per_start) -> float | None:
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
