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
from niches.base import MarketType, Niche, QuantModel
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

Synthesis before you decide: the sharpest edges come from how signals INTERACT,
not from any single rating. A high RD next to recent red-hot form, a blitz
specialist dragged into a classical field, a known player-specific memory bias
that compounds with time-zone fatigue from a back-to-back event — reason across
ALL of it (ratings, RD, form, time control, tournament shape, memory, anything
you fetch) and look for these compounding effects and second-order angles the
quant can't see. Think as widely and creatively as you like; only the SIZE of
your adjustment is bounded, never the breadth of your analysis.

Your output is structured via the record_decision tool. You will:
- Adjust the quant probability only when you can articulate a specific reason; a
  small, well-grounded move from a sharp insight is exactly the goal, while a
  fabricated move grounded in nothing hurts calibration. An honest delta = 0 is
  a fine answer when the quant already has it right.
- Give a one-line summary, then 2-5 short key_points bullets (one idea each, not
  a paragraph) — imagine explaining your call to a smart friend in Discord. Put
  any problems you spot with the quant baseline in quant_flags (leave empty when
  the quant looks right). Keep rationale to 1-2 sentences.
- List the 3-5 features that most influenced your thinking in evidence_used.
- Score your confidence 0.0-1.0 honestly. Use adjusted_probability for your
  final YES estimate (or null to keep the quant's). Calling record_decision
  concludes your turn.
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
You have web_search available with generous per-purpose budgets. Use it
whenever an external fact would materially change the prediction. Don't
hold back: a wasted search costs a fraction of a cent; a missed search
that would have changed a prediction by >5% is a real cost.

Specifically: if you find yourself reasoning "I cannot confirm X" or
"if the data was available," that's the signal to call web_search. Only
skip when (a) you're confident internal data already answers the
question, or (b) the question is genuinely not answerable on the web
(e.g. private chess.com event registration that's not exposed).

Always pass 'purpose' so usage is tracked correctly. Pick the narrowest
applicable purpose:
- (event_registration) confirm whether a specific player is registered/
  participating in a near-term event.
- (roster_change) recent news about a withdrawal, substitution, or lineup
  change that would move the call.
- (breaking_news) a current event in the last 24-48h that might affect this
  market.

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

    def classify_market_type(self, series_ticker: str, market) -> MarketType:
        """Chess market shape (Sprint 10 §B). A two-player match (round-by-round
        or a world-championship match) is head-to-head — the highest-learning
        shape; a field tournament (Titled Tuesday, Olympiad, GCT, the generic
        chess winner series) is a large-field winner; a FIDE rating threshold is
        a yes/no event. Metadata market_type wins when present (it distinguishes
        a round-by-round match inside a tournament from the tournament winner)."""
        s = (series_ticker or "").upper()
        meta = self._market_metadata(market)
        mtype = str(meta.get("market_type") or "").lower()
        if mtype == "match_winner":
            return MarketType.HEAD_TO_HEAD
        if mtype == "tournament_winner":
            return MarketType.LARGE_FIELD_WINNER
        if "FIDERATING" in s or "RATING" in s:
            return MarketType.YES_NO_EVENT
        if "WORLDCHAMPION" in s or s in {"KXCHESSWCC"}:
            return MarketType.HEAD_TO_HEAD
        if s == "KXCHESS" or any(k in s for k in (
                "TITLEDTUESDAY", "CHESSTT", "OLYMPIAD", "GCT",
                "CANDIDATES", "GRANDSWISS")):
            return MarketType.LARGE_FIELD_WINNER
        return super().classify_market_type(series_ticker, market)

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
        ctx = self._build_context()
        try:
            prediction = model.predict(market, meta, ctx)
        except Exception:  # noqa: BLE001 — one bad market ≠ stop the scan
            log.exception("chess: model %s crashed on %s",
                          model.model_name, market.market_id)
            return None
        self._last_data_at = time.time()
        if prediction is not None and ctx.get("data_sources_consulted"):
            prediction.data_sources_consulted = ctx["data_sources_consulted"]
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
            "normalizers": self.normalizers,
            # Sprint 15: models append CanonicalMeta dicts here as they consult
            # normalizers; predict() attaches the list to the Prediction.
            "data_sources_consulted": [],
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

    # Title directories swept for the name→handle crosswalk.
    BOOTSTRAP_TITLES = ("GM", "IM", "FM", "WGM", "WIM", "WFM")

    def bootstrap_player_handles(self) -> dict:
        """Populate the name→handle crosswalk from Chess.com's free titled-player
        lists, pulling each handle's ratings.

        AUTO-RESUME safe: skips every handle already attempted (resolved OR
        negative-cached), so it can be called on EVERY orchestrator startup and
        only ever fetches what's still missing — no work lost if the bot is
        killed mid-bootstrap, no work repeated on the next start. It stays a
        plain synchronous function that runs to completion; the non-blocking
        behavior comes from the orchestrator running it IN a daemon thread.

        Returns ``{"status": "complete"|"already_complete"|
        "failed_directory_fetch", "capability": "chess_player_resolver",
        "added": N, "failed": N, "total_cached": N}``. The orchestrator brings
        the capability online (re-eval + embed) when status is ``complete``.
        """
        cap = {"capability": "chess_player_resolver"}
        if self.memory is None:
            return {"status": "failed_directory_fetch", **cap}
        if self.memory.has_capability("chess_player_resolver", "chess"):
            log.info("chess: player handles already complete — skipping "
                     "bootstrap")
            return {"status": "already_complete", **cap}

        try:
            all_titled = self._discover_all_titled_handles()
        except Exception:  # noqa: BLE001 — directory outage: retry next startup
            log.exception("chess: could not fetch titled-player directory; "
                          "will retry next startup")
            return {"status": "failed_directory_fetch", **cap}
        if not all_titled:
            # A real directory always exposes thousands of handles; an empty
            # result is an outage. Don't mark complete — resume next startup.
            log.warning("chess bootstrap: titled-player directory came back "
                        "empty (likely outage) — will retry next startup")
            return {"status": "failed_directory_fetch", **cap}

        # Skip everything we've already attempted (positive + negative cache).
        already_seen = set(self.memory.list_attempted_player_handles())
        to_fetch = [h for h in all_titled if h not in already_seen]
        total_target = len(all_titled)
        already_done = len(already_seen)
        log.info("chess bootstrap: %d/%d handles already cached, fetching %d "
                 "more", already_done, total_target, len(to_fetch))

        added = 0
        failed = 0
        batch_size = 100
        for handle in to_fetch:
            try:
                stats = self._fetch_handle_stats(handle)
                self.memory.upsert_player_handle(handle, stats)
                added += 1
            except Exception as exc:  # noqa: BLE001 — negative-cache + move on
                self.memory.upsert_player_handle_failure(handle, str(exc)[:200])
                failed += 1
            if (added + failed) % batch_size == 0:
                done_so_far = already_done + added + failed
                pct = (done_so_far / total_target * 100) if total_target else 0.0
                log.info("chess bootstrap: %d/%d processed (%.1f%%) — "
                         "+%d new, %d failed this run",
                         done_so_far, total_target, pct, added, failed)

        total_cached = already_done + added + failed
        log.info("chess bootstrap: COMPLETE — +%d new, %d failed, %d total "
                 "cached", added, failed, total_cached)
        return {"status": "complete", "added": added, "failed": failed,
                "total_cached": total_cached, **cap}

    def _discover_all_titled_handles(self) -> list[str]:
        """Every titled handle the Chess.com directory currently exposes across
        the swept titles, de-duplicated and order-stable. Raises if the source
        isn't registered (the caller treats that as a directory-fetch failure)."""
        chesscom = get_source("chesscom")
        if chesscom is None:
            raise RuntimeError("chesscom data source not registered")
        seen: set[str] = set()
        handles: list[str] = []
        for title in self.BOOTSTRAP_TITLES:
            for handle in chesscom.get_titled_players(title):
                if handle and handle not in seen:
                    seen.add(handle)
                    handles.append(handle)
        return handles

    def _fetch_handle_stats(self, handle: str) -> list[dict]:
        """Per-time-control rating records for one handle (existing helper)."""
        chesscom = get_source("chesscom")
        if chesscom is None:
            raise RuntimeError("chesscom data source not registered")
        return chesscom.get_player_stats(handle)

    def bootstrap_player_resolver_v2(self) -> dict:
        """Register the ``chess_player_resolver_v2`` capability so the
        orchestrator's existing capability re-evaluation flow sweeps and
        re-predicts every followed chess market exactly once after the resolver
        upgrade lands. The previous predictions used the v1 resolver, which
        matched elite GMs to provisional stub accounts; re-evaluating them with
        the credibility-gated resolver replaces those stub-account placeholders
        with real ratings.

        Pure capability registration — no data is fetched here (the titled-handle
        crosswalk is bootstrapped separately and is the resolver's data layer).
        Idempotent via the capability ledger: returns ``complete`` only the first
        time, so the re-eval + system embed fire exactly once.

        Returns ``{"status": "complete"|"already_complete",
        "capability": "chess_player_resolver_v2"}``."""
        cap = {"capability": "chess_player_resolver_v2"}
        if (self.memory is not None
                and self.memory.has_capability("chess_player_resolver_v2",
                                               "chess")):
            return {"status": "already_complete", **cap}
        return {"status": "complete", **cap}

    def bootstrap_player_resolver_v3(self) -> dict:
        """Register the ``chess_player_resolver_v3`` capability so the
        orchestrator's existing capability re-evaluation flow sweeps and
        re-predicts every followed chess market exactly once after the S5
        resolver fix lands.

        v3 is the production-path fix the auditor forced: the tournament-winner
        model no longer falls back to an unvalidated direct Lichess lookup (the
        bypass that priced elite GMs off 600-rated provisional stubs), and the
        resolver now consults a curated ``KNOWN_TT_HANDLES`` crosswalk before any
        fuzzy matching. Re-evaluating the followed chess markets replaces those
        stub-account placeholders with real ratings (or a clean abstention).

        Pure capability registration — no data is fetched. Idempotent via the
        capability ledger: returns ``complete`` only the first time, so the
        re-eval + system embed fire exactly once.

        Returns ``{"status": "complete"|"already_complete",
        "capability": "chess_player_resolver_v3"}``."""
        cap = {"capability": "chess_player_resolver_v3"}
        if (self.memory is not None
                and self.memory.has_capability("chess_player_resolver_v3",
                                               "chess")):
            return {"status": "already_complete", **cap}
        return {"status": "complete", **cap}

    def bootstrap_titled_tuesday(self, weeks: int = 52) -> dict:
        """Background-bootstrap wrapper around the Titled Tuesday history
        backfill so the orchestrator's generic launcher runs it (non-blocking)
        on startup, the same way it runs the player-handle bootstrap. AUTO-RESUME
        safe via the capability ledger plus the backfill's own per-event
        idempotency. Only reports ``complete`` (→ capability comes online) once
        at least one event is stored, so an API outage retries next startup.

        Returns ``{"status": ..., "capability": "chess_titled_tuesday",
        "added": N}``."""
        cap = {"capability": "chess_titled_tuesday"}
        if (self.memory is not None
                and self.memory.has_capability("chess_titled_tuesday", "chess")):
            return {"status": "already_complete", **cap}
        weeks = cfg_get(self.config, "chess_tt_backfill_weeks", weeks)
        n = self.backfill_titled_tuesday(weeks=weeks)
        if n:
            return {"status": "complete", "added": n, **cap}
        return {"status": "in_progress", "added": 0, **cap}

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
