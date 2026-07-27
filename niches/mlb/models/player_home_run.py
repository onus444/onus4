"""MLB player home-run prop quant model (YES/NO).

Single responsibility: estimate P(a specific batter hits >= 1 home run in a
game). Models the batter's home runs as Poisson over the game's plate
appearances: ``lambda = PA x HR_per_PA x pitcher_factor x park_factor``, then
``P(>=1) = 1 - e^-lambda``. The batter's own season HR/PA is the real signal;
the opposing-starter HR-allowed rate and the park factor are optional matchup
refinements that default to neutral when the game context isn't resolved. An
optional bookmaker-consensus prior (event-odds) anchors the estimate when
available. Abstains (returns None) whenever the batter's rate can't be resolved.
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
from niches.mlb.player_knowledge import MLBPlayerKnowledge
from niches.mlb.models.poisson import prob_for_threshold
from niches.mlb.calibration import blend_weight_for
from niches.mlb.rolling_form import blend_rate
from niches.mlb.expected_pa import resolve as resolve_expected_pa

log = logging.getLogger(__name__)

MODEL_NAME = "mlb_player_home_run_v1"

# A regular starter sees ~4.1 plate appearances per game; league HR rate is the
# fallback the model uses to keep neutral matchup factors honest.
# Expected PA (and whether it was assumed) comes from one place:
# niches/mlb/expected_pa.py
LEAGUE_HR_PER_9 = 1.1   # ~league-average HR allowed per 9 IP


class MLBPlayerHomeRunModel(QuantModel):
    @property
    def model_name(self) -> str:
        return MODEL_NAME

    @property
    def market_type(self) -> str:
        return "player_home_run"

    @property
    def required_features(self) -> list[str]:
        return ["player_hr_rate"]

    @property
    def optional_features(self) -> list[str]:
        return ["opposing_pitcher", "park_factor", "consensus"]

    # ------------------------------------------------------------------
    def predict(self, market, metadata, context) -> Prediction | None:
        player = (metadata.get("subject_player_name")
                  or metadata.get("subject_player"))
        if not player:
            return None
        knowledge = _knowledge(context)
        if knowledge is None:
            return None

        hr_rate, _hit_rate, resolved_id = knowledge.batter_rates(
            player, mlb_id=metadata.get("subject_player_id"),
            team_id=metadata.get("subject_player_team_id"))
        if hr_rate is None or hr_rate <= 0:
            log.info("mlb_player_home_run: abstaining on %s — no HR rate for %r",
                     market.market_id, player)
            return None

        w_roll = blend_weight_for(context, self.market_type)
        if metadata.get("rolling_hr_rate") is not None:
            hr_rate = blend_rate(hr_rate, metadata.get("rolling_hr_rate"), w_roll)

        pa, pa_assumed = resolve_expected_pa(metadata)
        pitcher_factor = _pitcher_factor(metadata)
        platoon = float(metadata.get("platoon_factor") or 1.0)
        park_factor = _park_factor(metadata)
        weather = float(metadata.get("weather_hr_factor") or 1.0)
        statcast_hr = float(metadata.get("statcast_hr_factor") or 1.0)
        pitch_mix_hr = float(metadata.get("pitch_mix_hr_factor") or 1.0)
        lam = max(1e-4, pa * hr_rate * pitcher_factor * platoon
                  * park_factor * weather * statcast_hr * pitch_mix_hr)
        # Kalshi quotes HR props as "N+" (1+, sometimes 2+) — an at-least-N event.
        # Default N=1 (the classic yes/no homer), where P(>=1) == 1 - e^-lambda.
        hr_line = int(metadata.get("threshold") or 1)
        prob = prob_for_threshold(lam, hr_line,
                                  metadata.get("threshold_mode", "at_least"))

        consensus_info = _consensus_blend(context, player, "player_home_run")
        if consensus_info:
            w = consensus_info["weight"]
            prob = (1.0 - w) * prob + w * consensus_info["prob"]
        prob = max(0.02, min(0.85, prob))
        # Shrink toward this batter's empirical homer-rate vs THIS starter, if any.
        prob, mh = blend_matchup(prob, metadata.get("matchup_history"))

        memory = context.get("memory")
        brier, n = (memory.get_model_calibration(
            "mlb", self.model_name, self.market_type) if memory else (None, 0))
        comps = compute_confidence(
            required_features_present={"player_hr_rate": True},
            optional_features_present={
                "opposing_pitcher": pitcher_factor != 1.0,
                "park_factor": park_factor != 1.0,
                "consensus": consensus_info is not None,
                "platoon": platoon != 1.0,
                "statcast": statcast_hr != 1.0,
                "pitch_mix": pitch_mix_hr != 1.0,
                "lineup_pa": metadata.get("lineup_slot_pa") is not None,
                "rolling_form": metadata.get("rolling_hr_rate") is not None,
            },
            historical_brier=brier, settled_sample_size=n)

        return Prediction(
            niche="mlb", market_id=market.market_id, venue=market.venue,
            quant_prob=prob, model_name=self.model_name,
            confidence=comps.overall, confidence_components=comps.as_dict(),
            features={
                "market_type": self.market_type,
                "prop_target": (f"{player} {hr_line}+ home runs "
                                f"(YES = he homers {hr_line}+ time(s)); "
                                f"model expected HR {lam:.3f}"),
                "subject_player": player,
                "player_id": resolved_id,
                "threshold": hr_line,
                "hr_per_pa": round(hr_rate, 5),
                "expected_pa": round(pa, 2),
                # Visible when the lineup hadn't posted and the
                # league-typical count stood in (RULE 1 corollary 3).
                "expected_pa_assumed": pa_assumed,
                "pitcher_factor": round(pitcher_factor, 3),
                "platoon_factor": round(platoon, 3),
                "park_factor": round(park_factor, 3),
                "statcast_hr_factor": round(statcast_hr, 3),
                "pitch_mix_hr_factor": round(pitch_mix_hr, 3),
                "expected_hr": round(lam, 4),
                "consensus_prob": (consensus_info["prob"]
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
                f"{player}: {hr_rate:.4f} HR/PA x {pa:.1f} PA "
                f"(pitcher x{pitcher_factor:.2f}, park x{park_factor:.2f}) "
                f"= {lam:.3f} expected HR; P(>=1) = {prob:.3f}"),
            data_as_of=time.time())

    def update_from_outcome(self, prediction_record, outcome_yes, context):
        """Record this settled prop against the pair (batter vs the opposing
        starter) so the homer-vs-pitcher history sharpens over time."""
        feats = prediction_record.get("features") or {}
        record_prop_outcome(
            context.get("memory"), self.market_type,
            feats.get("subject_player"), feats, bool(outcome_yes),
            line=feats.get("threshold"), game_pk=feats.get("matched_game_pk"))


# --------------------------------------------------------- shared helpers
def _knowledge(context):
    """An ``MLBPlayerKnowledge`` from the predict context, or None when memory /
    the Stats API source aren't wired (the model then abstains)."""
    memory = context.get("memory")
    repo = getattr(memory, "mlb_players", None) if memory else None
    if repo is None:
        return None
    return MLBPlayerKnowledge(repo, context.get("mlb_stats_api"))


def _pitcher_factor(metadata) -> float:
    """Opposing-starter HR-allowed multiplier (HR/9 vs league avg), or 1.0 when
    the game/pitcher isn't resolved — a neutral, honest default."""
    hr9 = metadata.get("opp_pitcher_hr9")
    try:
        hr9 = float(hr9)
    except (TypeError, ValueError):
        return 1.0
    if hr9 <= 0:
        return 1.0
    return max(0.5, min(1.8, hr9 / LEAGUE_HR_PER_9))


def _park_factor(metadata) -> float:
    """Ballpark HR factor normalized to ~1.0 — the single rule lives in
    park_factors.normalize_park_factor (shared with the total-bases model)."""
    from niches.mlb.park_factors import normalize_park_factor
    return normalize_park_factor(metadata.get("park_factor"))


def _consensus_blend(context, player: str, market_type: str):
    """``{prob, weight}`` for the player-prop consensus anchor, or None. Shared by
    both prop models; weight scales with book count like the team-bet blend."""
    consensus = context.get("mlb_prop_consensus")
    blend_w = context.get("mlb_consensus_blend_weight", 0.0) or 0.0
    if consensus is None or blend_w <= 0:
        return None
    try:
        pc = consensus.for_player(player, market_type)
    except Exception as exc:  # noqa: BLE001 — consensus is optional
        log.info("mlb prop consensus lookup failed: %s", exc)
        return None
    if pc is None or pc.get("prob") is None:
        return None
    weight = blend_w * min(1.0, max(1, pc.get("books", 1)) / 3.0)
    return {"prob": round(float(pc["prob"]), 4), "weight": round(weight, 3)}
