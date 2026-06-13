"""Chess niche: the reference Niche implementation.

Data chain per player: roster-verified Lichess username first; for players
not in the roster, plausible usernames derived from the market title are
tried on Lichess, then Chess.com. If neither site knows the player, the
niche prices the market at its own implied probability — an explicit
"no model edge claimed" prediction that the edge engine will pass on
(and report, with the fee math showing why).
"""

from __future__ import annotations

import logging
import time
from typing import Optional

from config import cfg_get
from data_sources import get_source
from engine.prediction import Prediction
from niches.base import Niche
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
from venues.base import Market

log = logging.getLogger(__name__)

MARKET_PRIOR_MODEL = "chess_market_prior_v1"

# Sprint 5 (Addendum A1): the chess researcher prompt. The LLM is addressed as
# a chess domain expert — the features and data sources it reasons about are
# chess-specific and not interchangeable with any other niche.
CHESS_RESEARCHER_PROMPT = """\
You are an expert chess analyst and prediction-market researcher. You analyze
high-level chess matches (tournaments like Titled Tuesday, FIDE World Championship,
Grand Chess Tour, Chess Olympiad, FIDE Ratings markets) to refine a calibrated
quantitative probability estimate.

You are NOT making the final probability — a Glicko-based logistic model has already
produced a baseline. Your job is to refine it using context the model can't see:
recent form not yet in the rating, withdrawals or postponements, opening prep,
time-control specifics, and known biases from memory of past markets.

The features that matter most for chess match prediction:
1. Glicko/Elo rating differential at the relevant time control (blitz, rapid, classical).
2. Rating Deviation (RD) — high RD means the rating is uncertain, so the prior should
   be less confident.
3. Recent form: last 30 days, especially recent meetings between the same opponents.
4. Time control match: bullet/blitz/rapid/classical have meaningfully different skill
   distributions. A blitz GM may be ordinary at classical.
5. Tournament context: is this a swiss, arena, knockout, or round-robin? Field strength?
6. Player-specific known biases from memory: e.g. "Carlsen is consistently underpriced
   in Titled Tuesday markets by 0.06 across 47 past samples."
7. Withdrawals, time-zone fatigue (back-to-back tournaments), and known stand-ins.

The data sources available to you for chess analysis:
- Lichess API: live ratings, recent games, tournament listings, game history NDJSON.
- Chess.com API: ratings across time controls, recent games archive.
- Memory of past predictions on the same player, tournament, or market type.
- Web search: for breaking news (withdrawals, scandals, last-minute substitutions).

Your output is structured via the record_decision tool. You will:
- Adjust the quant probability ONLY when you have a specific articulable reason. Spurious
  adjustments hurt calibration and get your authority revoked.
- Write a 2-4 sentence rationale in plain English. Imagine explaining your call to a
  smart friend in Discord.
- List the 3-5 features that most influenced your thinking.
- Score your confidence 0.0-1.0 honestly.
- If you can name 1-2 specific chess data sources that would meaningfully improve
  future predictions (e.g. FIDE blitz API for specific time control accuracy,
  ChessBase opening databases, individual coach commentary feeds), list them in
  data_wishlist with concrete acquisition paths.

If the quant prediction is already solid, return delta=0 and say so. Honesty about
"nothing to add" is more valuable than fake adjustments.
"""

# The scope statement used by the series-classification prompt.
CHESS_SCOPE = (
    "High-level chess match and tournament outcomes — Titled Tuesday, the FIDE "
    "World Championship, Grand Chess Tour, Chess Olympiad, Candidates, Grand "
    "Swiss, and FIDE rating markets. Includes match-winner, tournament-winner, "
    "and rating-threshold markets about chess players and events. Excludes all "
    "other games, sports, esports, politics, economics, and weather."
)


class ChessNiche(Niche):
    name = "chess"
    data_source_names = ["lichess", "chesscom"]

    def __init__(self, config) -> None:
        super().__init__(config)
        self.chess_cfg = ChessConfig()
        self._last_data_at = 0.0

    @property
    def researcher_system_prompt(self) -> str:
        return CHESS_RESEARCHER_PROMPT

    @property
    def scope_definition(self) -> str:
        return CHESS_SCOPE

    def match_market(self, market: Market) -> bool:
        text = f"{market.title} {market.niche_hint}".lower()
        keywords = cfg_get(self.chess_cfg, "market_keywords", ["chess"])
        return any(k in text for k in keywords)

    def predict(self, market: Market) -> Optional[Prediction]:
        # Tournament-winner branch — single player vs field.
        meta = self._market_metadata(market)
        mtype = meta.get("market_type")
        if mtype == "tournament_winner" or (meta.get("player_a") and not meta.get("player_b")):
            player_name = meta.get("player_a")
            if not player_name:
                return None
            field_median, field_size = chess_model._field_for_tournament(
                meta.get("tournament"))
            rating = self._fetch_player_blitz_rating(player_name)
            prob = chess_model._tournament_winner_prob(
                rating, field_median, field_size)
            confidence = 0.45 if rating is not None else 0.20
            rationale = (
                f"{player_name} tournament winner: rating={rating}, "
                f"field median {field_median:.0f} (n≈{field_size}) "
                f"→ P(win)={prob:.3f}"
            )
            return Prediction(
                niche=self.name,
                market_id=market.market_id,
                venue=market.venue,
                quant_prob=prob,
                model_name=chess_model.TOURNAMENT_WINNER_MODEL_NAME,
                confidence=confidence,
                features={
                    "player_rating": rating,
                    "field_median": field_median,
                    "field_size": field_size,
                    "tournament": meta.get("tournament"),
                    "player_a": player_name,
                    "market_type": "tournament_winner",
                },
                rationale=rationale,
                data_as_of=self._last_data_at or time.time(),
            )

        tc = infer_time_control(market.title, self.chess_cfg)

        # Roster-verified usernames first; raw title fragments as fallback.
        matchup = parse_matchup(market.title, self.chess_cfg)
        if matchup is not None:
            cands_a, cands_b = [matchup[0]], [matchup[1]]
        else:
            frags = extract_matchup_fragments(market.title)
            if frags is None:
                log.debug("chess: cannot parse matchup from %r", market.title)
                return None
            cands_a = candidate_usernames(frags[0])
            cands_b = candidate_usernames(frags[1])

        feats_a = self._player_features(cands_a, tc)
        feats_b = self._player_features(cands_b, tc)
        if feats_a is None or feats_b is None:
            missing = [str(c) for c, f in ((cands_a, feats_a), (cands_b, feats_b))
                       if f is None]
            log.warning("chess: no rating on lichess or chess.com for %s "
                        "(market %r) — using market implied prior",
                        ", ".join(missing), market.title)
            return self._market_prior(market)

        features = MatchupFeatures(feats_a, feats_b, tc, self._last_data_at)

        # Memory-driven soft prior: apply learnings from past settled markets
        # (player strength vs market, per-tournament model bias) as a bounded
        # calibration shift BEFORE the model emits its number, so the AI layer
        # works from an already-better prior. No-op when memory is absent.
        meta = market.raw.get("metadata", {}) if isinstance(market.raw, dict) else {}
        shift, learn_feats = self._memory_calibration(meta)

        prob, confidence, rationale = chess_model.win_probability(
            features, self.chess_cfg, calibration_shift=shift
        )
        feat_dict = features.to_dict()
        feat_dict.update(learn_feats)
        return Prediction(
            niche=self.name,
            market_id=market.market_id,
            venue=market.venue,
            quant_prob=prob,
            model_name=chess_model.MODEL_NAME,
            confidence=confidence,
            features=feat_dict,
            rationale=rationale,
            data_as_of=self._last_data_at,
        )

    def _memory_calibration(self, meta: dict) -> tuple[float, dict]:
        """Compute a bounded calibration shift (probability points for player A)
        from MarketMemory learnings, plus extra features for provenance.

        Sources, all grounded in realized outcomes:
          * ``model_calibration`` for the tournament — correct systematic model
            bias (we shift opposite the measured bias).
          * ``player_strength`` for each player — markets that historically
            under/overprice a player pull the prior toward the realized rate.
          * historical win rate for player A — surfaced as a feature.
        """
        memory = getattr(self, "memory", None)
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
                    # We run `bias` too high → shift down by that much.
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
                delta = val.get("delta", 0.0)  # true_rate − implied
                shift += sign * delta * float(ln.get("confidence", 0.5))
                feats[f"learn_{'a' if sign > 0 else 'b'}_delta"] = delta

        player_pull(meta.get("player_a"), +1.0)
        player_pull(meta.get("player_b"), -1.0)

        # Historical win rate for player A as a feature (cross-market signal).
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

    def _fetch_player_blitz_rating(self, player_name: str) -> float | None:
        """Look up a player's Lichess blitz rating; None on any failure."""
        lichess = get_source("lichess")
        if lichess is None:
            return None
        roster = cfg_get(self.chess_cfg, "player_roster", {})
        candidates: list[str] = []
        frag = player_name.strip().lower()
        for key, username in roster.items():
            if key in frag:
                candidates.append(username)
                break
        if not candidates:
            candidates = candidate_usernames(player_name)
        for username in candidates:
            try:
                ratings = lichess.get({"kind": "player", "username": username})
            except Exception as exc:  # noqa: BLE001
                log.info("chess: lichess lookup of %r failed: %s", username, exc)
                continue
            for r in ratings:
                if (r.get("player") == username.lower()
                        and r.get("time_control") == "blitz"
                        and r.get("rating") is not None):
                    self._last_data_at = max(
                        self._last_data_at,
                        r.get("fetched_at", time.time()),
                    )
                    return float(r["rating"])
        return None

    # ------------------------------------------------------------ data
    def _player_features(self, candidates: list[str],
                         time_control: str) -> Optional[PlayerFeatures]:
        """Try each candidate username on Lichess, then Chess.com. Returns
        the first resolvable PlayerFeatures, else None."""
        min_games = cfg_get(self.config, "chess_min_player_games", 10)
        for source_name in ("lichess", "chesscom"):
            source = get_source(source_name)
            if source is None:
                continue
            for username in candidates:
                try:
                    ratings = source.get({"kind": "player",
                                          "username": username})
                except Exception as exc:  # noqa: BLE001 — dead feed must not kill the scan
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
                except Exception as exc:  # noqa: BLE001 — form degrades to 0.5
                    log.info("chess: %s games for %r failed: %s",
                             source_name, username, exc)
                    games = []
                feats = build_player_features(username, time_control,
                                              ratings, games,
                                              min_games=min_games)
                if feats is not None:
                    self._last_data_at = max(
                        self._last_data_at,
                        max((r.get("fetched_at", 0.0) for r in ratings),
                            default=time.time()),
                    )
                    return feats
        return None

    def _market_prior(self, market: Market) -> Optional[Prediction]:
        """No rating data anywhere: the market's own implied probability is
        the prior, no model edge claimed — the edge engine will pass."""
        mid = market.mid
        if mid is None:
            return None
        self._last_data_at = time.time()
        return Prediction(
            niche=self.name,
            market_id=market.market_id,
            venue=market.venue,
            quant_prob=mid,
            model_name=MARKET_PRIOR_MODEL,
            confidence=0.1,
            features={"market_mid": mid},
            rationale=("players not found on lichess or chess.com — "
                       "market implied probability used as prior, "
                       "no model edge claimed"),
            data_as_of=self._last_data_at,
        )

    def upcoming_tournaments(self) -> list[dict]:
        """Lichess arena tournaments inside the configured lookahead window
        (surface area for a tournament-market scanner)."""
        lichess = get_source("lichess")
        hours = cfg_get(self.config, "chess_scan_lookahead_hours", 48)
        if lichess is None or not hasattr(lichess, "get_upcoming_tournaments"):
            return []
        return lichess.get_upcoming_tournaments(max_hours_ahead=hours)

    def backtest(self, limit: int = 200) -> dict:
        return chess_model.backtest(self.chess_cfg, limit)

    def data_freshness(self) -> float:
        return self._last_data_at or time.time()
