"""Read-only Kalshi market data (no auth needed for public market endpoints).

This is a DataSource, distinct from venues/kalshi.py (the execution venue).
The paper venue also leans on this source for real orderbooks to simulate
fills against.

Kalshi prices come back in cents; we normalize to [0,1] dollars immediately
so nothing downstream ever sees cents.
"""

from __future__ import annotations

import time
from typing import Any

from config import cfg_get
from data_sources.base import DataSource
from venues.base import Market, Orderbook, OrderbookLevel


class KalshiOddsSource(DataSource):
    name = "kalshi_odds"
    description = (
        "Live Kalshi market prices. Query: {kind: 'markets', series: optional "
        "str, status: 'open'} or {kind: 'orderbook', ticker: str}. Returns "
        "bid/ask/volume per market."
    )
    min_request_interval = 0.6
    cache_ttl = 60.0    # prices go stale fast; keep this short

    def __init__(self, config=None) -> None:
        super().__init__()
        self.base_url = cfg_get(config, "kalshi_api_base",
                                "https://api.elections.kalshi.com/trade-api/v2")

    def fetch(self, query: dict) -> Any:
        kind = query.get("kind", "markets")
        if kind == "markets":
            params = {"status": query.get("status", "open"), "limit": 200}
            if query.get("series"):
                params["series_ticker"] = query["series"]
            return {"kind": kind,
                    "data": self._get_json(f"{self.base_url}/markets", params=params)}
        if kind == "orderbook":
            ticker = query["ticker"]
            return {"kind": kind, "ticker": ticker,
                    "data": self._get_json(f"{self.base_url}/markets/{ticker}/orderbook")}
        raise ValueError(f"unknown kalshi_odds query kind: {kind}")

    def normalize(self, raw: Any) -> list[dict]:
        if raw.get("kind") == "markets":
            out = []
            for m in raw["data"].get("markets", []):
                out.append({
                    "source": self.name,
                    "record_type": "market",
                    "market_id": m.get("ticker", ""),
                    "title": m.get("title", ""),
                    "category": m.get("category", ""),
                    "yes_bid": _cents(m.get("yes_bid")),
                    "yes_ask": _cents(m.get("yes_ask")),
                    "volume": m.get("volume", 0),
                    "open_interest": m.get("open_interest", 0),
                    "close_time": m.get("close_time", ""),
                    "fetched_at": time.time(),
                })
            return out
        if raw.get("kind") == "orderbook":
            ob = raw["data"].get("orderbook", {}) or {}
            return [{
                "source": self.name,
                "record_type": "orderbook",
                "market_id": raw["ticker"],
                # Kalshi returns [[price_cents, qty], ...]; "yes" levels are
                # bids to buy YES, "no" levels are bids to buy NO (i.e. offers
                # of YES at 1 - price).
                "yes_bids": [[_cents(p), q] for p, q in (ob.get("yes") or [])],
                "no_bids": [[_cents(p), q] for p, q in (ob.get("no") or [])],
                "fetched_at": time.time(),
            }]
        return []

    # ------------------------------------------------------- typed helpers
    def get_markets(self, series: str = "") -> list[Market]:
        records = self.get({"kind": "markets", "series": series} if series
                           else {"kind": "markets"})
        out = []
        for r in records:
            out.append(Market(
                market_id=r["market_id"],
                venue="kalshi",
                title=r["title"],
                niche_hint=r["category"],
                yes_bid=r["yes_bid"],
                yes_ask=r["yes_ask"],
                volume=r["volume"],
                open_interest=r["open_interest"],
                raw=r,
            ))
        return out

    def get_orderbook(self, ticker: str) -> Orderbook:
        records = self.get({"kind": "orderbook", "ticker": ticker})
        rec = records[0] if records else {}
        yes_bids = sorted(
            (OrderbookLevel(p, q) for p, q in rec.get("yes_bids", []) if p is not None),
            key=lambda l: -l.price,
        )
        # NO bids at price p are YES asks at (1 - p); best ask = lowest.
        yes_asks = sorted(
            (OrderbookLevel(round(1.0 - p, 4), q)
             for p, q in rec.get("no_bids", []) if p is not None),
            key=lambda l: l.price,
        )
        return Orderbook(market_id=ticker, yes_bids=yes_bids, yes_asks=yes_asks)

    def health_query(self) -> dict:
        return {"kind": "markets"}


def _cents(v) -> float | None:
    if v is None:
        return None
    return round(float(v) / 100.0, 4)
