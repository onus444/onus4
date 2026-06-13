"""Kalshi series/event/market catalog source.

Adapted from the SOY BOYS ``SeriesScanner``, refit into onus4's ``DataSource``
ABC. Single responsibility: it knows the Kalshi catalog — the series → event →
market ticker hierarchy — and nothing else. It does NOT decide which markets
are relevant; that is the discovery layer's job (``discovery/``).

Why a dedicated source rather than reusing ``KalshiOddsSource``: the odds
source is tuned for hot price polling (60s cache, single-page market pulls);
the catalog is a cold, broad sweep of the *entire* open-market universe
(30-min cache, full pagination). Different volatility, different cache, same
public unauthenticated endpoints.

Kalshi prices come back in cents; we normalize to [0,1] dollars immediately so
nothing downstream ever sees cents — same convention as ``kalshi_odds``.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Optional

from config import cfg_get
from data_sources.base import DataSource

log = logging.getLogger(__name__)

# Volatility-matched cache TTLs per query kind (seconds). Defaults; the live
# values come from config so an operator can retune without a code change.
_SERIES_TTL = 3600.0        # the series catalog barely changes hour-to-hour
_OPEN_MARKETS_TTL = 1800.0  # the open-market universe drifts over ~30 min

# Safety cap on pagination so a malformed cursor can never spin forever. Sized
# generously (Kalshi's full open universe is a few thousand markets at 200/page
# = ~20-30 pages); we only WARN once the count gets implausible, we don't
# truncate at 50 anymore (Sprint 4: that was clipping Titled Tuesday off the
# back pages). 250 pages × 200 = 50,000 markets — far past anything real.
_MAX_PAGES = 250
# A real Kalshi sweep should never need this many pages; crossing it means a
# pathological cursor or a category filter that isn't filtering.
_PAGES_SANITY_WARN = 200
# Kalshi's documented per-page maximum.
_PAGE_LIMIT = 200


class KalshiCatalogSource(DataSource):
    """Fetches and caches the Kalshi series/event catalog.

    Provides the raw catalog to discovery modules. Does NOT decide which
    markets are relevant — that is the discovery layer's job.
    """

    name = "kalshi_catalog"
    description = (
        "Kalshi market CATALOG (not live prices). Query: "
        "{kind: 'open_markets', category: optional str} for the full open-"
        "market universe, {kind: 'series'} for the series catalog, "
        "{kind: 'series_markets', series_ticker: str}, or "
        "{kind: 'event_markets', event_ticker: str}. Returns ticker hierarchy "
        "(series/event/market), titles, categories, volume, bid/ask. Used by "
        "the discovery layer to find which markets a niche should predict."
    )
    min_request_interval = 0.6
    cache_ttl = _OPEN_MARKETS_TTL

    def __init__(self, config=None) -> None:
        super().__init__()
        self.base_url = cfg_get(config, "kalshi_api_base",
                                "https://api.elections.kalshi.com/trade-api/v2")
        self._open_ttl = cfg_get(config, "discovery_cache_ttl_seconds",
                                 _OPEN_MARKETS_TTL)

    def cache_ttl_for(self, query: dict) -> float:
        if query.get("kind") == "series":
            return _SERIES_TTL
        if query.get("kind") in ("open_markets", "series_markets"):
            return self._open_ttl
        return self.cache_ttl

    # ------------------------------------------------------------ fetch
    def fetch(self, query: dict) -> Any:
        kind = query.get("kind", "open_markets")
        if kind == "ping":
            return {"kind": kind,
                    "data": self._get_json(f"{self.base_url}/markets",
                                           params={"limit": 1})}
        if kind == "series":
            return {"kind": kind, "data": self._paginate(
                f"{self.base_url}/series", "series",
                params={"limit": 200})}
        if kind == "open_markets":
            params = {"status": "open", "limit": 200}
            if query.get("category"):
                params["category"] = query["category"]
            return {"kind": kind, "data": self._paginate(
                f"{self.base_url}/markets", "markets", params=params)}
        if kind == "series_markets":
            params = {"status": "open", "limit": 200,
                      "series_ticker": query["series_ticker"]}
            return {"kind": "open_markets", "data": self._paginate(
                f"{self.base_url}/markets", "markets", params=params)}
        if kind == "event_markets":
            ticker = query["event_ticker"]
            data = self._get_json(f"{self.base_url}/events/{ticker}",
                                  params={"with_nested_markets": "true"})
            event = data.get("event", {}) or {}
            return {"kind": "open_markets",
                    "event": event,
                    "data": event.get("markets", []) or data.get("markets", [])}
        raise ValueError(f"unknown kalshi_catalog query kind: {kind}")

    def _paginate(self, url: str, key: str, params: dict) -> list[dict]:
        """Follow Kalshi's ``cursor`` pagination to completion (capped).

        Throttles between pages so a full sweep stays polite to the public
        API even though the base class only throttles per ``get()`` call.
        """
        out: list[dict] = []
        cursor = ""
        for page in range(_MAX_PAGES):
            page_params = dict(params)
            if cursor:
                page_params["cursor"] = cursor
            if page > 0:
                self._throttle()
            payload = self._get_json(url, params=page_params)
            out.extend(payload.get(key, []) or [])
            cursor = payload.get("cursor", "") or ""
            if page + 1 == _PAGES_SANITY_WARN:
                # Not a truncation — a smell. 40,000+ records means something
                # is wrong (no filter applied, or a cursor loop).
                log.warning("kalshi_catalog: %s crossed %d pages (~%d records) "
                            "— suspiciously large, check the query filter",
                            url, _PAGES_SANITY_WARN,
                            _PAGES_SANITY_WARN * _PAGE_LIMIT)
            if not cursor:
                break
        else:
            log.error("kalshi_catalog: hit hard page cap (%d) paginating %s — "
                      "cursor never terminated; catalog truncated", _MAX_PAGES,
                      url)
        return out

    # --------------------------------------------------------- normalize
    def normalize(self, raw: Any) -> list[dict]:
        kind = raw.get("kind")
        if kind == "series":
            return [self._series_record(s) for s in raw.get("data", [])]
        if kind in ("open_markets", "ping"):
            data = raw.get("data", [])
            if isinstance(data, dict):  # the "ping" single-page shape
                data = data.get("markets", []) or []
            return [self._market_record(m) for m in data]
        return []

    @staticmethod
    def _series_record(s: dict) -> dict:
        return {
            "source": "kalshi_catalog",
            "record_type": "series",
            "series_ticker": s.get("ticker", ""),
            "title": s.get("title", ""),
            "category": s.get("category", ""),
            "frequency": s.get("frequency", ""),
            "fetched_at": time.time(),
        }

    @staticmethod
    def _market_record(m: dict) -> dict:
        event_ticker = m.get("event_ticker", "") or ""
        # Series ticker isn't always on the market object; it's the stable
        # prefix of the event ticker (KXCHESSTT-25JUN17 → KXCHESSTT).
        series_ticker = (m.get("series_ticker", "")
                         or (event_ticker.split("-")[0] if event_ticker else ""))
        return {
            "source": "kalshi_catalog",
            "record_type": "market",
            "ticker": m.get("ticker", ""),
            "event_ticker": event_ticker,
            "series_ticker": series_ticker,
            "title": m.get("title", "") or m.get("subtitle", ""),
            "subtitle": m.get("subtitle", "") or m.get("yes_sub_title", ""),
            "category": m.get("category", ""),
            "yes_bid": _cents(m.get("yes_bid")),
            "yes_ask": _cents(m.get("yes_ask")),
            "volume": m.get("volume", 0) or 0,
            "open_interest": m.get("open_interest", 0) or 0,
            "close_time": m.get("close_time", "") or "",
            "status": m.get("status", "") or "",
            "fetched_at": time.time(),
        }

    # ------------------------------------------------ convenience methods
    def get_all_series(self, force_refresh: bool = False) -> list[dict]:
        """GET /series, paginated, ~1-hour cache. Returns the raw series list."""
        query = {"kind": "series"}
        if force_refresh:
            self._evict(query)
        return self.get(query)

    def get_series_markets(self, series_ticker: str) -> list[dict]:
        """Open markets in one series (GET /markets?series_ticker=X)."""
        if not series_ticker:
            return []
        return self.get({"kind": "series_markets",
                         "series_ticker": series_ticker})

    def get_event_markets(self, event_ticker: str) -> list[dict]:
        """Markets nested under one event (GET /events/{ticker})."""
        if not event_ticker:
            return []
        return self.get({"kind": "event_markets", "event_ticker": event_ticker})

    def get_all_open_markets(self, category: Optional[str] = None,
                             limit: int = 200) -> list[dict]:
        """The full open-market universe (paginated, 30-min cache).

        ``limit`` is the per-page size hint; pagination always runs to
        completion regardless. ``category`` filters server-side when given.
        """
        query = {"kind": "open_markets"}
        if category:
            query["category"] = category
        return self.get(query)

    def search_markets(self, keyword: str) -> list[dict]:
        """Case-insensitive substring search over the CACHED open-market
        catalog (title + ticker). No API call — fast and cheap, runs against
        already-fetched data."""
        kw = (keyword or "").lower().strip()
        if not kw:
            return []
        return [m for m in self.get_all_open_markets()
                if kw in m.get("title", "").lower()
                or kw in m.get("ticker", "").lower()
                or kw in m.get("subtitle", "").lower()]

    def get_market_status(self, ticker: str) -> dict:
        """Live status/result for one market — used by the settlement poller.

        Returns ``{"status": str, "outcome_yes": Optional[bool]}``. A
        finalized/settled market carries a non-null ``outcome_yes``. Never
        cached (settlement is a one-time transition we must catch promptly).
        """
        self._throttle()
        data = self._get_json(f"{self.base_url}/markets/{ticker}")
        m = data.get("market", {}) or {}
        status = m.get("status", "") or ""
        result = (m.get("result", "") or "").lower()
        outcome_yes: Optional[bool]
        if result == "yes":
            outcome_yes = True
        elif result == "no":
            outcome_yes = False
        else:
            outcome_yes = None
        return {"status": status, "outcome_yes": outcome_yes,
                "volume": m.get("volume", 0) or 0}

    def _evict(self, query: dict) -> None:
        import json
        key = json.dumps(query, sort_keys=True, default=str)
        with self._lock:
            self._cache.pop(key, None)

    def health_query(self) -> dict:
        return {"kind": "ping"}


def _cents(v) -> Optional[float]:
    if v is None:
        return None
    return round(float(v) / 100.0, 4)
