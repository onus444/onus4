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
from niches.base import Niche, QuantModel
from niches.chess import model as chess_model
from niches.chess.config import ChessConfig
from niches.chess.models.match_winner import (
    MARKET_PRIOR_MODEL,
    ChessMatchWinnerModel,
)
from niches.chess.models.tournament_winner import ChessTournamentWinnerModel
from niches.chess.player_resolver import PlayerResolver
from niches.chess.titled_tuesday_history import TitledTuesdayHistory
from venues.base import Market

log = logging.getLogger(__name__)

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

For Titled Tuesday markets specifically: chess.com does not expose a public
registration API ahead of time, but the live event lobby at chess.com IS
search-indexed. When you need to confirm whether a specific player is
registered/participating in a near-term Titled Tuesday event, use web_search
with a query like:
    "Titled Tuesday {date} chess.com {player_name}"
or for live event status:
    "chess.com Titled Tuesday live {date}"
Use this tool selectively — only when participation is genuinely
load-bearing for the call (e.g. obscure entrants where confidence in
participation would swing your call by >10%).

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
        # Sprint 7: per-market-type QuantModel registry. Each model is built
        # once; the niche owns shared helpers (the player resolver, the TT
        # history) and passes them via context.
        self.models: dict[str, QuantModel] = {
            "match_winner": ChessMatchWinnerModel(config),
            "tournament_winner": ChessTournamentWinnerModel(config),
        }
        # Built lazily in _build_context once ``memory`` has been injected.
        self._player_resolver: PlayerResolver | None = None
        self._tt_history: TitledTuesdayHistory | None = None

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
        """Dispatch to the QuantModel registered for the market's type. The
        per-market-type logic lives in ``niches/chess/models/`` now — this is
        pure routing (Sprint 7)."""
        meta = self._market_metadata(market)
        market_type = meta.get("market_type") or "unknown"
        model = self.models.get(market_type)
        if model is None:
            # A single named player with no opponent is a tournament-winner
            # market; otherwise default to the match-winner model, which itself
            # falls back to a market-implied prior when it can't parse a matchup.
            model = (self.models["tournament_winner"]
                     if (meta.get("player_a") and not meta.get("player_b"))
                     else self.models["match_winner"])
        try:
            prediction = model.predict(market, meta, self._build_context())
        except Exception:  # noqa: BLE001 — one bad market ≠ stop the scan
            log.exception("chess: model %s crashed on %s",
                          model.model_name, market.market_id)
            return None
        self._last_data_at = time.time()
        return prediction

    def _build_context(self) -> dict:
        """Shared handles the models predict against. The niche owns the player
        resolver and TT history and hands them down here — core/ never sees
        them (SRP: chess data stays inside the chess niche)."""
        if self._player_resolver is None:
            self._player_resolver = PlayerResolver(
                memory=self.memory, lichess=get_source("lichess"),
                chesscom=get_source("chesscom"), config=self.config,
                roster=cfg_get(self.chess_cfg, "player_roster", {}))
        return {
            "memory": self.memory,
            "player_resolver": self._player_resolver,
            "lichess": get_source("lichess"),
            "chesscom": get_source("chesscom"),
            "niche_name": "chess",
        }

    def _uninformed_prior(self, market: Market) -> Optional[Prediction]:
        """No model could price this market type at all — emit a floor-confidence
        implied prior so the market is still tracked, never bet (edge passes)."""
        mid = getattr(market, "mid", None)
        return Prediction(
            niche=self.name, market_id=market.market_id, venue=market.venue,
            quant_prob=mid if mid is not None else 0.5,
            model_name=MARKET_PRIOR_MODEL, confidence=0.05,
            features={"market_mid": mid}, rationale="no model for market type",
            data_as_of=time.time())

    # --------------------------------------------------- one-time data builds
    def player_resolver(self) -> PlayerResolver:
        """The niche's player resolver, building it on first use."""
        self._build_context()
        return self._player_resolver

    def titled_tuesday_history(self) -> TitledTuesdayHistory:
        if self._tt_history is None:
            self._tt_history = TitledTuesdayHistory(
                memory=self.memory, chesscom=get_source("chesscom"),
                config=self.config)
        return self._tt_history

    def bootstrap_player_handles(self,
                                 titles: tuple = ("GM", "IM", "FM")) -> int:
        """Populate the name→handle crosswalk from Chess.com's free titled-player
        lists, pulling each handle's ratings. ~thousands of unauthenticated
        calls; run once. Returns the number of handles stored."""
        chesscom = get_source("chesscom")
        if chesscom is None or self.memory is None:
            return 0
        stored = 0
        for title in titles:
            for handle in chesscom.get_titled_players(title):
                try:
                    stats = chesscom.get_player_stats(handle)
                except Exception:  # noqa: BLE001 — one dead handle ≠ stop
                    stats = []
                ratings = {r.get("time_control"): r.get("rating")
                           for r in stats if r.get("rating") is not None}
                self.memory.set_player_handle(
                    handle, handle=handle, platform="chesscom",
                    blitz_rating=ratings.get("blitz"),
                    rapid_rating=ratings.get("rapid"),
                    classical_rating=ratings.get("classical"))
                stored += 1
        log.info("chess: bootstrapped %d titled-player handles", stored)
        return stored

    def backfill_titled_tuesday(self, weeks: int = 52) -> int:
        return self.titled_tuesday_history().backfill(weeks=weeks)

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
