"""Chess match-winner QuantModel (Sprint 7).

This is the existing Glicko-expectation head-to-head logic, lifted verbatim out
of ``ChessNiche.predict``'s if/elif into its own object. The pure math still
lives in ``niches/chess/model.py`` (and stays directly backtestable); this class
owns feature assembly, the memory-driven calibration shift, and the objective
confidence breakdown.
"""

from __future__ import annotations

import logging
import time

from config import cfg_get
from engine.confidence import compute_confidence
from engine.prediction import Prediction
from niches.base import QuantModel
from niches.chess import model as chess_model
from niches.chess.config import ChessConfig
from niches.chess.features import (
    MatchupFeatures,
    PlayerFeatures,
    build_player_features,
    candidate_usernames,
    extract_matchup_fragments,
    infer_time_control,
    parse_matchup,
)

log = logging.getLogger(__name__)

MARKET_PRIOR_MODEL = "chess_market_prior_v1"


class ChessMatchWinnerModel(QuantModel):
    def __init__(self, config) -> None:
        self.config = config
        self.chess_cfg = ChessConfig()

    @property
    def model_name(self) -> str:
        return chess_model.MODEL_NAME

    @property
    def market_type(self) -> str:
        return "match_winner"

    @property
    def required_features(self) -> list[str]:
        return ["rating_a", "rating_b"]

    @property
    def optional_features(self) -> list[str]:
        return ["form_a", "form_b", "sharp_rating_a", "sharp_rating_b"]

    # ------------------------------------------------------------------
    def predict(self, market, metadata, context) -> Prediction:
        tc = infer_time_control(market.title, self.chess_cfg)

        # Roster-verified usernames first; raw title fragments as fallback.
        matchup = parse_matchup(market.title, self.chess_cfg)
        if matchup is not None:
            cands_a, cands_b = [matchup[0]], [matchup[1]]
        else:
            frags = extract_matchup_fragments(market.title)
            if frags is None:
                # Metadata may still name the players (discovery extracted them).
                a, b = metadata.get("player_a"), metadata.get("player_b")
                if a and b:
                    cands_a = candidate_usernames(a)
                    cands_b = candidate_usernames(b)
                else:
                    return self._uninformed(market, "cannot parse matchup")
            else:
                cands_a = candidate_usernames(frags[0])
                cands_b = candidate_usernames(frags[1])

        feats_a = self._player_features(cands_a, tc, context)
        feats_b = self._player_features(cands_b, tc, context)
        if feats_a is None or feats_b is None:
            return self._market_prior(market)

        features = MatchupFeatures(feats_a, feats_b, tc, time.time())
        shift, learn_feats = self._memory_calibration(metadata, context)
        prob, _legacy_conf, rationale = chess_model.win_probability(
            features, self.chess_cfg, calibration_shift=shift)

        memory = context.get("memory")
        brier, n_settled = (memory.get_model_calibration(
            "chess", self.model_name, self.market_type) if memory else (None, 0))
        comps = compute_confidence(
            required_features_present={
                "rating_a": True, "rating_b": True,
            },
            optional_features_present={
                "form_a": feats_a.recent_games > 0,
                "form_b": feats_b.recent_games > 0,
                "sharp_rating_a": not feats_a.provisional,
                "sharp_rating_b": not feats_b.provisional,
            },
            historical_brier=brier,
            settled_sample_size=n_settled,
        )

        feat_dict = features.to_dict()
        feat_dict.update(learn_feats)
        feat_dict["market_type"] = self.market_type
        return Prediction(
            niche="chess",
            market_id=market.market_id,
            venue=market.venue,
            quant_prob=prob,
            model_name=self.model_name,
            confidence=comps.overall,
            confidence_components=comps.as_dict(),
            features=feat_dict,
            rationale=rationale,
            data_as_of=time.time(),
        )

    # ----------------------------------------------------------- internals
    def _player_features(self, candidates, time_control, context):
        """First resolvable PlayerFeatures across the context's chess sources."""
        min_games = cfg_get(self.config, "chess_min_player_games", 10)
        for source_name in ("lichess", "chesscom"):
            source = context.get(source_name)
            if source is None:
                continue
            for username in candidates:
                try:
                    ratings = source.get({"kind": "player",
                                          "username": username})
                except Exception as exc:  # noqa: BLE001
                    log.info("chess: %s lookup of %r failed: %s",
                             source_name, username, exc)
                    continue
                if not any(r.get("player") == username.lower()
                           and r.get("time_control") == time_control
                           and r.get("rating") is not None for r in ratings):
                    continue
                try:
                    games = source.get({"kind": "recent_games",
                                        "username": username})
                except Exception as exc:  # noqa: BLE001
                    log.info("chess: %s games for %r failed: %s",
                             source_name, username, exc)
                    games = []
                feats = build_player_features(username, time_control, ratings,
                                              games, min_games=min_games)
                if feats is not None:
                    return feats
        return None

    def _memory_calibration(self, meta, context):
        """Bounded calibration shift (probability points for player A) from
        MarketMemory learnings, plus provenance features. No-op without memory.
        Lifted from the niche so the model owns its learning hook."""
        memory = context.get("memory")
        if memory is None:
            return 0.0, {}
        cap = cfg_get(self.config, "ai_max_abs_adjustment", 0.08)
        shift = 0.0
        feats: dict = {}

        tournament = meta.get("tournament")
        if tournament:
            for ln in memory.get_learnings("chess", subject=str(tournament)):
                if ln.get("learning_type") == "model_calibration":
                    bias = (ln.get("value", {}) or {}).get("avg_model_bias", 0.0)
                    shift -= bias * float(ln.get("confidence", 0.5))
                    feats["learn_model_bias"] = bias

        def player_pull(subject, sign):
            nonlocal shift
            if not subject:
                return
            for ln in memory.get_learnings("chess", subject=str(subject)):
                if ln.get("learning_type") != "player_strength":
                    continue
                val = ln.get("value", {}) or {}
                delta = val.get("delta", 0.0)
                shift += sign * delta * float(ln.get("confidence", 0.5))
                feats[f"learn_{'a' if sign > 0 else 'b'}_delta"] = delta

        player_pull(meta.get("player_a"), +1.0)
        player_pull(meta.get("player_b"), -1.0)

        subj_a = meta.get("player_a")
        if subj_a:
            hist = memory.get_market_history_for_subject("chess", str(subj_a))
            settled = [h for h in hist if h.get("settled")]
            if settled:
                wins = sum(1 for h in settled if h.get("outcome_yes"))
                feats["hist_win_rate_a"] = round(wins / len(settled), 3)
                feats["hist_n_a"] = len(settled)

        shift = max(-cap, min(cap, shift))
        return shift, feats

    def _market_prior(self, market) -> Prediction:
        """No rating data anywhere: the market's own implied probability is the
        prior, no model edge claimed — the edge engine will pass."""
        mid = getattr(market, "mid", None)
        prob = mid if mid is not None else 0.5
        return Prediction(
            niche="chess",
            market_id=market.market_id,
            venue=market.venue,
            quant_prob=prob,
            model_name=MARKET_PRIOR_MODEL,
            confidence=0.1,
            features={"market_mid": mid, "market_type": self.market_type},
            rationale=("players not found on lichess or chess.com — market "
                       "implied probability used as prior, no model edge claimed"),
            data_as_of=time.time(),
        )

    def _uninformed(self, market, reason: str) -> Prediction:
        mid = getattr(market, "mid", None)
        return Prediction(
            niche="chess",
            market_id=market.market_id,
            venue=market.venue,
            quant_prob=mid if mid is not None else 0.5,
            model_name=MARKET_PRIOR_MODEL,
            confidence=0.05,
            features={"market_mid": mid, "market_type": self.market_type,
                      "reason": reason},
            rationale=f"uninformed prior: {reason}",
            data_as_of=time.time(),
        )
