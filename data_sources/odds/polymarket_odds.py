"""Read-only Polymarket odds via the Gamma API.

IMPORTANT (mid-2026 reality): Polymarket's APIs are geoblocked for US IPs and
the US relaunch is iOS-only with no programmatic write access. This source is
therefore best-effort read-only — useful as a cross-venue sanity check on
prices when reachable (e.g. via permitted infrastructure), and it degrades
gracefully (health_check unhealthy, empty results) when blocked. Execution on
Polymarket is stubbed in venues/polymarket.py until access changes.
"""

from __future__ import annotations

import json
import time
from typing import Any

from config import cfg_get
from data_sources.base import DataSource


class PolymarketOddsSource(DataSource):
    name = "polymarket_odds"
    description = (
        "Polymarket market prices (read-only, may be geoblocked from US IPs). "
        "Query: {kind: 'markets', search: optional str}. Useful for cross-"
        "checking Kalshi prices on overlapping events."
    )
    min_request_interval = 1.0
    cache_ttl = 120.0

    def __init__(self, config=None) -> None:
        super().__init__()
        self.base_url = cfg_get(config, "polymarket_gamma_base",
                                "https://gamma-api.polymarket.com")

    def fetch(self, query: dict) -> Any:
        params = {"active": "true", "closed": "false", "limit": 100}
        if query.get("search"):
            params["title_like"] = query["search"]
        return self._get_json(f"{self.base_url}/markets", params=params)

    def normalize(self, raw: Any) -> list[dict]:
        out = []
        for m in raw if isinstance(raw, list) else []:
            prices = m.get("outcomePrices")
            if isinstance(prices, str):
                try:
                    prices = json.loads(prices)
                except json.JSONDecodeError:
                    prices = []
            yes_price = None
            if prices:
                try:
                    yes_price = float(prices[0])
                except (TypeError, ValueError):
                    yes_price = None
            out.append({
                "source": self.name,
                "record_type": "market",
                "market_id": str(m.get("id", "")),
                "title": m.get("question", ""),
                "yes_price": yes_price,
                "volume": float(m.get("volume", 0) or 0),
                "fetched_at": time.time(),
            })
        return out

    def health_query(self) -> dict:
        return {"kind": "markets"}
