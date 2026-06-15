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
from niches.mlb.ticker_parser import parse_mlb_ticker

log = logging.getLogger(__name__)


class MLBDiscovery(NicheDiscovery):
    # The KXMLB* series MLB owns. These claim immediately (no LLM); anything else
    # never reaches the LLM unless a keyword hint matches.
    SERIES_ALLOWLIST = {
        "KXMLBGAME", "KXMLBSERIES", "KXMLBTOTALRUNS", "KXMLBPLAYOFF",
        "KXMLBWORLDSERIES",
    }
    SERIES_DENYLIST: set[str] = set()
    KEYWORD_HINTS = ["mlb", "baseball", "world series"]

    # Series prefixes whose markets MLB recognizes, for the fallback scan.
    KNOWN_SERIES_PREFIXES = (
        "KXMLBGAME", "KXMLBSERIES", "KXMLBTOTALRUNS", "KXMLBPLAYOFF",
        "KXMLBWORLDSERIES",
    )

    def __init__(self, matcher=None, memory=None) -> None:
        self.matcher = matcher
        self.memory = memory
        # Instance-local copies so the running allowlist can grow without leaking
        # across instances/tests (mirrors cs2).
        self.SERIES_ALLOWLIST = set(type(self).SERIES_ALLOWLIST)
        self.SERIES_DENYLIST = set(type(self).SERIES_DENYLIST)

    @property
    def niche_name(self) -> str:
        return "mlb"

    # ----------------------------------------------------- market type
    def classify_market_type(self, series_ticker: str, market) -> MarketType:
        """MLB market shape (Sprint 10 §B). Daily game and series winners and
        playoff games are head-to-head (~0.50 priors — the highest-learning
        shape); total-runs is over/under; the World Series is a season-long
        large field that settles YES once a year."""
        s = (series_ticker or "").upper()
        if s.startswith("KXMLBTOTALRUNS"):
            return MarketType.OVER_UNDER
        if s.startswith("KXMLBWORLDSERIES"):
            return MarketType.LARGE_FIELD_WINNER
        if s.startswith(("KXMLBGAME", "KXMLBSERIES", "KXMLBPLAYOFF")):
            return MarketType.HEAD_TO_HEAD
        return MarketType.DECLINED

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
        meta = parse_mlb_ticker(ticker)
        meta["game"] = "MLB"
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
