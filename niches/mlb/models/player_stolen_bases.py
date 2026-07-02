"""MLB player stolen-base prop quant model ("Player: N+ stolen bases").

Single responsibility: estimate P(a specific batter records >= N stolen bases in a
game). Models the count as Poisson over the player's season SB-per-game rate —
the dominant signal for a speed prop — refined multiplicatively by the matchup
layers the SB enrichment stamps when present (sprint speed, opposing catcher
caught-stealing rate, the runner's own attempt success), the same shape the
other prop models use for matchup factors, so confidence rises only when the
layers are there. A market consensus line, when present, blends in. Abstains
when the line or the player's SB rate can't be resolved (most players never
run, and the model should say nothing rather than invent a rate).
"""

from __future__ import annotations

import logging
import time

from engine.confidence import compute_confidence
from engine.prediction import Prediction
from niches.base import QuantModel
from niches.mlb.models.player_home_run import _consensus_blend, _knowledge
from niches.mlb.models.poisson import prob_for_threshold

log = logging.getLogger(__name__)

MODEL_NAME = "mlb_player_stolen_bases_v1"
# Below this season SB-per-game rate a player isn't a real base-stealing threat,
# so an SB prop on him is a trivial "won't steal" fade (just the base rate, no
# signal). ~0.12/game ≈ 18+ SB over a full season. Gating here keeps the ledger
# to meaningful steal opportunities instead of flooding it with noise fades.
_MIN_SB_PER_GAME = 0.12


class MLBPlayerStolenBasesModel(QuantModel):
    @property
    def model_name(self) -> str:
        return MODEL_NAME

    @property
    def market_type(self) -> str:
        return "player_stolen_bases"

    @property
    def required_features(self) -> list[str]:
        return ["player_sb_rate", "threshold"]

    @property
    def optional_features(self) -> list[str]:
        return ["consensus", "sprint_speed", "opp_catcher", "success_rate"]

    def predict(self, market, metadata, context) -> Prediction | None:
        threshold = metadata.get("threshold")
        player = (metadata.get("subject_player_name")
                  or metadata.get("subject_player"))
        if threshold is None or not player:
            return None
        sb_per_game, resolved_id = _sb_rate(player, metadata, context)
        if sb_per_game is None or sb_per_game < _MIN_SB_PER_GAME:
            # No rate, or not a genuine base-stealing threat — an SB prop on a
            # non-runner is a trivial fade, so make no angle at all.
            log.info("mlb_player_stolen_bases: abstaining on %s — not a base-"
                     "stealing threat (%r)", market.market_id, player)
            return None

        # Matchup refinement: fold in whichever enrichment layers are present
        # (each factor already bounded by the enrichment). Absent layers leave
        # the season rate untouched — and are counted against confidence below.
        lam = max(1e-4, sb_per_game)
        for key in ("sb_speed_factor", "sb_catcher_factor",
                    "sb_success_factor"):
            f = metadata.get(key)
            if f is not None:
                lam *= float(f)
        line_mode = metadata.get("threshold_mode", "at_least")
        prob = prob_for_threshold(lam, float(threshold), line_mode)

        consensus_info = _consensus_blend(context, player, self.market_type)
        if consensus_info:
            w = consensus_info["weight"]
            prob = (1.0 - w) * prob + w * consensus_info["prob"]
        prob = max(0.02, min(0.85, prob))

        memory = context.get("memory")
        brier, n = (memory.get_model_calibration(
            "mlb", self.model_name, self.market_type) if memory else (None, 0))
        comps = compute_confidence(
            required_features_present={"player_sb_rate": True, "threshold": True},
            optional_features_present={
                "consensus": consensus_info is not None,
                "sprint_speed": metadata.get("sb_speed_factor") is not None,
                "opp_catcher": metadata.get("sb_catcher_factor") is not None,
                "success_rate": metadata.get("sb_success_factor") is not None,
            },
            historical_brier=brier, settled_sample_size=n)

        line = int(threshold) if float(threshold).is_integer() else threshold
        rationale = (f"{player}: {sb_per_game:.3f} SB/game "
                     f"= {lam:.3f} expected SB; P(>= {line}) = {prob:.3f}")
        sb_reasons = metadata.get("sb_reasons") or []
        if sb_reasons:
            rationale += "; " + "; ".join(sb_reasons)
        return Prediction(
            niche="mlb", market_id=market.market_id, venue=market.venue,
            quant_prob=prob, model_name=self.model_name,
            confidence=comps.overall, confidence_components=comps.as_dict(),
            features={
                "market_type": self.market_type,
                "prop_target": (f"{player} {line}+ stolen bases "
                                f"(YES = at least); model expects {lam:.2f} SB"),
                "subject_player": player,
                "player_id": resolved_id,
                "threshold": threshold,
                "sb_per_game": round(sb_per_game, 4),
                "expected_stolen_bases": round(lam, 4),
                # The matchup layers that refined the rate (absent when the
                # enrichment couldn't resolve them) — the auditable WHY.
                "sprint_speed_fps": metadata.get("sprint_speed_fps"),
                "sb_speed_factor": metadata.get("sb_speed_factor"),
                "opp_catcher_name": metadata.get("opp_catcher_name"),
                "opp_catcher_cs_pct": metadata.get("opp_catcher_cs_pct"),
                "sb_catcher_factor": metadata.get("sb_catcher_factor"),
                "sb_success_rate": metadata.get("sb_success_rate"),
                "sb_success_factor": metadata.get("sb_success_factor"),
                "matched_game_pk": metadata.get("matched_game_pk"),
            },
            rationale=rationale,
            data_as_of=time.time())


def _sb_rate(player, metadata, context):
    """``(sb_per_game, resolved_id)`` from the player's season line, or
    ``(None, id)``. SB/game is the per-game stolen-base rate the Poisson uses."""
    know = _knowledge(context)
    api = context.get("mlb_stats_api")
    if know is None or api is None or not hasattr(api, "get_batter_season_stats"):
        return None, metadata.get("subject_player_id")
    rid = know.resolve_id(player, mlb_id=metadata.get("subject_player_id"),
                          team_id=metadata.get("subject_player_team_id"))
    if rid is None:
        return None, None
    season = api.get_batter_season_stats(rid) or {}
    sb, games = season.get("SB"), season.get("G")
    if not sb or not games:
        return None, rid
    return float(sb) / float(games), rid
