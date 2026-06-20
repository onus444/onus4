"""MLB pitcher strikeouts over/under prop quant model.

Single responsibility: estimate P(a named starting pitcher records > line
strikeouts in a game). Models strikeouts as Poisson over the start's innings:
``lambda = (K/9) x (expected_IP / 9) x opponent_factor``, then ``P(X > line)``.

The pitcher's own season K/9 and innings-per-start are the real signal; the
opposing lineup's team strikeout rate (high-K offenses inflate punchouts) is an
optional matchup refinement that defaults to neutral when the game isn't
resolved. Abstains (None) whenever the line or the pitcher's K/9 can't resolve.

This is the strongest-fit MLB prop for the data we have: probable starters are
known in advance and the pitcher's K-rate is a stable, id-keyed season stat.
"""

from __future__ import annotations

import logging
import time

from engine.confidence import compute_confidence
from engine.prediction import Prediction
from niches.base import QuantModel
from niches.mlb.matchup_history import blend as blend_matchup
from niches.mlb.matchup_history import record_prop_outcome
from niches.mlb.models.poisson import poisson_over
from niches.mlb.player_knowledge import MLBPlayerKnowledge

log = logging.getLogger(__name__)

MODEL_NAME = "mlb_pitcher_strikeouts_v1"

# Innings a healthy MLB starter is expected to work when we can't derive it from
# the pitcher's own IP-per-start, and the league-average lineup strikeout rate
# the opponent factor is measured against.
DEFAULT_IP_PER_START = 5.3
LEAGUE_BAT_K_PCT = 0.225
# Bounds keep a single great/poor matchup from dominating the season rate.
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
        return ["opp_team_k", "expected_ip"]

    # ------------------------------------------------------------------
    def predict(self, market, metadata, context) -> Prediction | None:
        threshold = metadata.get("threshold")
        if threshold is None:
            return None  # no line, no over/under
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

        expected_ip = _expected_ip(metadata, ip_per_start)
        opp_factor = _opponent_factor(metadata)
        lam = max(0.05, float(k9) * (expected_ip / 9.0) * opp_factor)
        prob_over = poisson_over(lam, float(threshold))
        prob_over = max(0.03, min(0.97, prob_over))
        # Shrink toward this pitcher's empirical over-rate vs THIS lineup, if any.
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
            },
            historical_brier=brier, settled_sample_size=n)

        return Prediction(
            niche="mlb", market_id=market.market_id, venue=market.venue,
            quant_prob=prob_over, model_name=self.model_name,
            confidence=comps.overall, confidence_components=comps.as_dict(),
            features={
                "market_type": self.market_type,
                # One-line statement of exactly what this prop is, so the AI
                # researcher's Features block names the target unambiguously.
                "prop_target": (f"pitcher strikeouts O/U {threshold} "
                                f"(YES = over); model expects {lam:.2f} K"),
                "subject_player": pitcher,
                "player_id": resolved_id,
                "threshold": threshold,
                "pitcher_k9": round(float(k9), 3),
                "expected_ip": round(expected_ip, 2),
                "opp_team_k_pct": metadata.get("opp_team_k_pct"),
                "opp_factor": round(opp_factor, 3),
                "expected_strikeouts": round(lam, 3),
                # Opponent identity (persisted so settlement can record the
                # pair) + the head-to-head record that nudged this estimate.
                "opponent_team_id": metadata.get("opponent_team_id"),
                "matched_game_pk": metadata.get("matched_game_pk"),
                "matchup_history": mh,
            },
            rationale=(
                f"{pitcher}: {float(k9):.2f} K/9 x {expected_ip:.1f} IP "
                f"(opponent x{opp_factor:.2f}) = {lam:.2f} expected K; "
                f"Poisson P(> {threshold}) = {prob_over:.3f}"),
            data_as_of=time.time())

    def update_from_outcome(self, prediction_record, outcome_yes, context):
        """Record this settled start against the pair (pitcher vs the opposing
        lineup) so the strikeout-vs-team history sharpens over time."""
        feats = prediction_record.get("features") or {}
        record_prop_outcome(
            context.get("memory"), self.market_type,
            feats.get("subject_player"), feats, bool(outcome_yes),
            line=feats.get("threshold"), game_pk=feats.get("matched_game_pk"))


# --------------------------------------------------------- helpers
def _knowledge(context):
    memory = context.get("memory")
    repo = getattr(memory, "mlb_players", None) if memory else None
    if repo is None:
        return None
    return MLBPlayerKnowledge(repo, context.get("mlb_stats_api"))


def _expected_ip(metadata, ip_per_start) -> float:
    """Innings to project for this start: an explicit override, else the
    pitcher's own season IP-per-start, else the league default — all clamped to a
    plausible starter range."""
    raw = metadata.get("expected_ip")
    if raw is None:
        raw = ip_per_start
    try:
        ip = float(raw) if raw is not None else DEFAULT_IP_PER_START
    except (TypeError, ValueError):
        ip = DEFAULT_IP_PER_START
    return max(_MIN_IP, min(_MAX_IP, ip))


def _opponent_factor(metadata) -> float:
    """Multiplier from the opposing lineup's strikeout rate vs league average, or
    1.0 when the opponent isn't resolved — a neutral, honest default."""
    k_pct = metadata.get("opp_team_k_pct")
    try:
        k_pct = float(k_pct)
    except (TypeError, ValueError):
        return 1.0
    if k_pct <= 0:
        return 1.0
    return max(_MIN_OPP_FACTOR, min(_MAX_OPP_FACTOR, k_pct / LEAGUE_BAT_K_PCT))
