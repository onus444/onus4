"""Chess tournament-winner QuantModel (Sprint 7, v2).

The v1 niche branch priced a single player vs the field with ``(per_round_p)^10``,
which floored at 0.001 for everyone and produced garbage when name resolution
failed (rating defaulted to 1500). v2:

  * resolves the player to a real handle + rating via the PlayerResolver
    (no more 1500 placeholder for "Wesley So");
  * prices from EMPIRICAL Titled Tuesday base rates — the player's own
    historical win rate if we have ≥3 of their events, else the historical win
    rate of players in their rating band — falling back to the formula only
    when we have no history at all;
  * reports an objective confidence built from feature completeness + the
    model's own settled-outcome calibration.
"""

from __future__ import annotations

import logging
import time

from engine.confidence import compute_confidence
from engine.prediction import Prediction
from niches.base import QuantModel
from niches.chess import model as chess_model
from niches.chess.config import ChessConfig

log = logging.getLogger(__name__)

MODEL_NAME = "chess_tournament_winner_v2"
# Below this many of a player's own events we don't trust their personal rate.
_MIN_PLAYER_EVENTS = 3
# Below this many band entries the rating-tier rate is too noisy to use.
_MIN_TIER_ENTRIES = 5


class ChessTournamentWinnerModel(QuantModel):
    def __init__(self, config) -> None:
        self.config = config
        self.chess_cfg = ChessConfig()

    @property
    def model_name(self) -> str:
        return MODEL_NAME

    @property
    def market_type(self) -> str:
        return "tournament_winner"

    @property
    def required_features(self) -> list[str]:
        return ["player_rating"]

    @property
    def optional_features(self) -> list[str]:
        return ["empirical_winrate", "field_median"]

    # ------------------------------------------------------------------
    def predict(self, market, metadata, context) -> Prediction | None:
        memory = context.get("memory")
        player_name = metadata.get("player_a")
        field_median, field_size = chess_model._field_for_tournament(
            metadata.get("tournament"))

        handle, rating = self._resolve(player_name, context)

        # S4 abstention: no confident handle → return None instead of
        # fabricating a 0.001 floor signal. The orchestrator runs the AI in
        # standalone (no-baseline) mode; the edge engine never bets a
        # fabricated number. Pairs with the resolver fix (S5).
        if handle is None:
            log.info("chess_tournament_winner_v2: abstaining on %s "
                     "(unresolved subject %r)", market.market_id, player_name)
            return None
        # Resolved to an account but no usable rating → also abstain. The
        # resolver should already reject these; this is defense in depth.
        if rating is None or rating < 2000:
            log.info("chess_tournament_winner_v2: abstaining on %s "
                     "(no usable rating for %s)", market.market_id, handle)
            return None

        prob, method, empirical_used = self._probability(
            handle, rating, field_size, memory)

        # Objective confidence: how much of what we need we had, plus the
        # model's own settled track record on this market type.
        brier, n_settled = (memory.get_model_calibration(
            "chess", self.model_name, self.market_type) if memory else (None, 0))
        comps = compute_confidence(
            required_features_present={"player_rating": rating is not None},
            optional_features_present={
                "empirical_winrate": empirical_used,
                "field_median": True,
            },
            historical_brier=brier,
            settled_sample_size=n_settled,
        )

        rating_s = f"{rating:.0f}" if rating is not None else "unresolved"
        rationale = (
            f"{player_name or '?'} tournament winner: handle={handle or '—'}, "
            f"rating={rating_s}, field median {field_median:.0f} "
            f"(n≈{field_size}) → P(win)={prob:.3f} [{method}]")

        return Prediction(
            niche="chess",
            market_id=market.market_id,
            venue=market.venue,
            quant_prob=prob,
            model_name=self.model_name,
            confidence=comps.overall,
            confidence_components=comps.as_dict(),
            features={
                "player_a": player_name,
                "player_handle": handle,
                "player_rating": rating,
                "field_median": field_median,
                "field_size": field_size,
                "tournament": metadata.get("tournament"),
                "market_type": self.market_type,
                "winrate_method": method,
            },
            rationale=rationale,
            data_as_of=time.time(),
        )

    # ----------------------------------------------------------- internals
    def _resolve(self, player_name, context) -> tuple[str | None, float | None]:
        """(handle, blitz_rating) via the credibility-gated PlayerResolver, or
        (None, None) when no confident handle exists.

        There is intentionally NO direct-lookup fallback here. The earlier code
        path, on a resolver miss, did a raw Lichess username guess and accepted
        ANY rating — that is exactly how an elite GM ("Sevian") got priced off a
        600-rated provisional stub account in production (the auditor caught it).
        The resolver already validates elite-credibility and prefers the curated
        crosswalk; if IT can't find a credible handle, the right move is to
        abstain, not to re-introduce the unvalidated guess."""
        if not player_name:
            return (None, None)
        resolver = context.get("player_resolver")
        if resolver is None:
            return (None, None)
        res = resolver.resolve(player_name)
        if not res:
            return (None, None)
        rating = res.get("blitz_rating") or res.get("rapid_rating")
        return (res.get("handle"),
                float(rating) if rating is not None else None)

    def _probability(self, handle, rating, field_size, memory
                     ) -> tuple[float, str, bool]:
        """(prob, method, empirical_used). Empirical player rate → rating-tier
        rate → formula fallback."""
        emp = self._empirical_winrate(handle, rating, field_size, memory)
        if emp is not None:
            return (self._clamp(emp), "empirical_player", True)
        tier = self._rating_tier_winrate(rating, field_size, memory)
        if tier is not None:
            return (self._clamp(tier), "rating_tier", True)
        return (chess_model._tournament_winner_prob(rating, field_size=field_size),
                "formula", False)

    def _empirical_winrate(self, handle, rating, field_size, memory):
        """If we have ≥3 past Titled Tuesdays where this player participated,
        return their actual win rate. Otherwise None (caller falls back)."""
        if memory is None or not handle:
            return None
        wr, n = memory.get_tt_handle_winrate(handle)
        return wr if n >= _MIN_PLAYER_EVENTS else None

    def _rating_tier_winrate(self, rating, field_size, memory):
        """Historical win rate of players within ±50 rating of this player —
        the calibration table the AI kept asking for, derived from stored TT
        results."""
        if memory is None or rating is None:
            return None
        wr, n = memory.get_tt_rating_band_winrate(int(rating), band=50)
        return wr if n >= _MIN_TIER_ENTRIES else None

    @staticmethod
    def _clamp(p: float) -> float:
        return max(0.001, min(0.60, float(p)))
