"""MLB-specific Kalshi market discovery.

Implements ``NicheDiscovery`` for MLB — series-first, same shape as cs2/chess.
MLB tickers are highly structured (KXMLBGAME-26JUN15LADNYM-LAD), so metadata
extraction is pure ticker parsing (zero LLM tokens): the ``DiscoveryCoordinator``
claims allowlisted KXMLB* series and ``claim_series_markets`` turns each into a
``DiscoveredMarket`` with teams/date/threshold pulled from the ticker.
"""

from __future__ import annotations

import logging
from typing import Optional

from discovery.market_discovery import DiscoveredMarket, NicheDiscovery
from niches.base import MarketType
from niches.mlb.known_teams import known_team
from niches.mlb.labels import PLAYER_PROP_TYPES, bet_type_label
from niches.mlb.prop_learner import MLBPropLearner
from niches.mlb.prop_ticker_patterns import known_prop_prefixes, parse_known_prop
from niches.mlb.ticker_parser import parse_mlb_ticker

log = logging.getLogger(__name__)

# Metadata team-code keys to enrich with canonical name + id, paired with the
# output key prefixes. Deterministic (curated crosswalk, no network) so it's
# safe to run for every discovered market.
_TEAM_ROLE_KEYS = ("subject_team", "opponent_team", "home_team", "away_team")


class MLBDiscovery(NicheDiscovery):
    # The niche is PLAYER PROPS ONLY: it no longer claims game/series/totals/
    # world-series markets (betting on who wins a game is removed). Player-prop
    # series prefixes aren't known up front, so nothing is hard-coded here — the
    # keyword hints below route candidate series to the LLM series matcher, which
    # grows the allowlist once, and ``MLBPropLearner`` then learns the prop
    # ticker body format once (home run / hits / strikeouts).
    # The confirmed daily single-game PLAYER-PROP series (verified against the
    # live Kalshi catalog via scripts/diagnose_mlb_prop_tickers.py). Seeded here
    # so they are claimed deterministically with ZERO LLM — the niche keeps
    # discovering and pricing props even when the LLM is disabled or out of
    # credits. The prefix→type map lives in prop_ticker_patterns (single source
    # of truth); this mirrors its keys.
    SERIES_ALLOWLIST: set[str] = set(known_prop_prefixes())
    # Explicitly refuse the legacy team/game and the many MLB non-player-prop
    # series (winners, futures, awards, totals) so a stray keyword never claims
    # them — the niche is player-props only.
    SERIES_DENYLIST: set[str] = {
        "KXMLBGAME", "KXMLBSERIES", "KXMLBTOTALRUNS", "KXMLBPLAYOFF",
        "KXMLBWORLDSERIES", "KXMLBTOTAL", "KXMLBTEAMTOTAL", "KXMLBSPREAD",
        "KXMLBF5", "KXMLBF5TOTAL", "KXMLBF5SPREAD", "KXMLBRFI", "KXMLBEXTRAS",
    }
    # Hints route a series to the LLM only when it ISN'T already allow/denylisted.
    # Kept tight (the prop series are allowlisted, so hints exist only to catch a
    # genuinely new prop shape) — broad words like "player"/"hits" matched ~150
    # non-prop series and swamped the LLM batch.
    KEYWORD_HINTS = ["strikeouts prop", "player prop", "to record a hit",
                     "to hit a home run"]

    # No hard-coded prop prefixes — the fallback scan claims nothing by prefix;
    # prop series are found via the LLM matcher and learned per series.
    KNOWN_SERIES_PREFIXES: tuple[str, ...] = ()

    def __init__(self, matcher=None, memory=None) -> None:
        self.matcher = matcher
        self.memory = memory
        # Instance-local copies so the running allowlist can grow without leaking
        # across instances/tests (mirrors cs2).
        self.SERIES_ALLOWLIST = set(type(self).SERIES_ALLOWLIST)
        self.SERIES_DENYLIST = set(type(self).SERIES_DENYLIST)
        self._prop_learner: Optional[MLBPropLearner] = None

    @property
    def niche_name(self) -> str:
        return "mlb"

    # ----------------------------------------------------- market type
    def classify_market_type(self, series_ticker: str, market) -> MarketType:
        """MLB market shape for the prioritizer. Player props only: a home-run
        prop is a binary yes/no event; hits and pitcher-strikeout props are
        over/under lines. The shape comes from the learned metadata stamped at
        discovery time, never a hard-coded prefix. Anything else (legacy game/
        team markets) is declined."""
        mtype = self._metadata_market_type(market)
        if mtype == "player_home_run":
            return MarketType.YES_NO_EVENT
        if mtype in ("player_hits", "player_strikeouts", "player_total_bases",
                     "player_hits_runs_rbis"):
            return MarketType.OVER_UNDER
        return MarketType.DECLINED

    @staticmethod
    def _metadata_market_type(market) -> Optional[str]:
        """The ``market_type`` already stamped on a market's metadata, tolerant
        of either a dict or a venue ``Market`` (``.metadata`` / ``.raw``)."""
        meta = getattr(market, "metadata", None)
        if not isinstance(meta, dict):
            raw = getattr(market, "raw", None)
            if isinstance(raw, dict):
                meta = raw.get("metadata")
            elif isinstance(market, dict):
                meta = market.get("metadata") or market
        return meta.get("market_type") if isinstance(meta, dict) else None

    # --------------------------------------------------------- claim
    def claim_series_markets(self, markets: list[dict]) -> list[DiscoveredMarket]:
        claimed: dict[str, DiscoveredMarket] = {}
        for m in markets:
            try:
                meta = self.extract_metadata(m) or {"matched_by": "series"}
                meta.setdefault("matched_by", "series")
                self._claim(m, claimed, metadata=meta)
            except Exception:  # noqa: BLE001 — one bad market ≠ stop the series
                log.exception("mlb discovery: claim_series_markets failed on %r",
                              m.get("ticker"))
        return list(claimed.values())

    def claim_markets(self, all_markets: list[dict]) -> list[DiscoveredMarket]:
        """Full-catalog fallback scan (used only when series-first discovery is
        empty). Claims any market under a known KXMLB* series prefix."""
        claimed: dict[str, DiscoveredMarket] = {}
        try:
            for m in all_markets:
                series = (m.get("series_ticker", "") or "").upper()
                ticker = (m.get("ticker", "") or "").upper()
                if (series in self.SERIES_ALLOWLIST
                        or ticker.startswith(self.KNOWN_SERIES_PREFIXES)):
                    self._claim(m, claimed)
        except Exception:  # noqa: BLE001 — discovery must never crash a scan
            log.exception("mlb discovery: claim_markets failed")
        return list(claimed.values())

    # --------------------------------------------------------- metadata
    def extract_metadata(self, market: dict) -> Optional[dict]:
        ticker = market.get("ticker") or market.get("market_id") or ""
        if not ticker:
            return None
        # Known PLAYER-PROP series parse deterministically with zero LLM and are
        # tried FIRST — so a prop ticker never hits the team/game parser (which
        # would log a noisy 'unknown series prefix' for every one of the ~2000
        # daily prop markets). Only a non-prop ticker falls through to
        # parse_mlb_ticker, then to the self-learning path for an unknown series.
        prop = parse_known_prop(market)
        if prop is not None and not prop.get("parse_incomplete"):
            meta = prop
        else:
            meta = parse_mlb_ticker(ticker)
            if meta.get("market_type") in (None, "unknown"):
                learned = self._learn_prop(market)
                meta = learned or prop or meta
        meta["game"] = "MLB"
        return self._enrich(meta)

    def _learn_prop(self, market: dict) -> Optional[dict]:
        """Resolve a player-prop market's metadata via the learned-pattern store
        (deterministic) or, for a brand-new series, the budget-gated learner.
        None when it isn't a prop we model or the LLM is unavailable."""
        if self.memory is None:
            return None
        if self._prop_learner is None:
            self._prop_learner = MLBPropLearner(
                matcher=self.matcher, memory=self.memory,
                budget=getattr(self, "budget", None),
                config=getattr(self.matcher, "config", None))
        try:
            return self._prop_learner.learn(market)
        except Exception:  # noqa: BLE001 — one odd market never stops discovery
            log.exception("mlb discovery: prop learn failed on %r",
                          market.get("ticker"))
            return None

    @staticmethod
    def _enrich(meta: dict) -> dict:
        """Stamp the deterministic, network-free identity + bet-type facts the
        prioritizer, dashboard, and Discord all read: each team short code gets
        its canonical name and MLB Stats API id, and a human ``bet_type`` label
        names the kind of bet at a glance (and to sort/filter by). Pure curated
        lookups — never a network call, so it runs for every discovered market."""
        # A clear, sortable name for the TYPE of bet (Game Winner, Total Runs…).
        meta["bet_type"] = bet_type_label(meta.get("market_type"))
        for key in _TEAM_ROLE_KEYS:
            code = meta.get(key)
            if not code:
                continue
            resolved = known_team(str(code))
            if resolved is None:
                continue
            team_id, canonical, _short = resolved
            meta[f"{key}_name"] = canonical
            meta.setdefault(f"{key}_id", team_id)
        return meta

    # ----------------------------------------------------------- helpers
    def _claim(self, m: dict, claimed: dict[str, DiscoveredMarket],
               metadata: Optional[dict] = None) -> None:
        ticker = m.get("ticker", "")
        if not ticker or ticker in claimed:
            return
        meta = metadata if metadata is not None else (self.extract_metadata(m) or {})
        claimed[ticker] = DiscoveredMarket(
            market_id=ticker,
            event_ticker=m.get("event_ticker", ""),
            series_ticker=m.get("series_ticker", ""),
            title=m.get("title", ""),
            niche="mlb",
            closes_at=str(m.get("close_time", "") or ""),
            yes_bid=m.get("yes_bid"),
            yes_ask=m.get("yes_ask"),
            volume=int(m.get("volume", 0) or 0),
            category=m.get("category", ""),
            metadata=meta,
        )
