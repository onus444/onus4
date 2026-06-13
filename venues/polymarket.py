"""Polymarket venue — read-only for now (mid-2026 US reality).

Polymarket's US relaunch is iOS-only with no official programmatic write
access, and the international API is geoblocked for US IPs. Reads delegate to
the PolymarketOddsSource; every write raises VenueWriteNotSupported with a
clear message. When programmatic US access arrives, implementing the write
methods here is the ONLY change needed — the Venue interface, Guardian gates,
and orchestrator routing already treat it like any other venue.
"""

from __future__ import annotations

import logging

from data_sources.odds.polymarket_odds import PolymarketOddsSource
from venues.base import (
    Balance, Fill, Market, Order, Orderbook, Venue, VenueWriteNotSupported,
)

log = logging.getLogger(__name__)

_WRITE_MSG = (
    "Polymarket is read-only: no official programmatic write access for US "
    "users as of mid-2026 (iOS-only relaunch; international API geoblocked). "
    "Use the 'kalshi' venue for execution."
)


class PolymarketVenue(Venue):
    name = "polymarket"

    def __init__(self, config) -> None:
        self.config = config
        self._odds = PolymarketOddsSource(config)

    def get_markets(self, niche_hint: str = "") -> list[Market]:
        records = self._odds.get({"kind": "markets"})
        out = []
        for r in records:
            price = r.get("yes_price")
            out.append(Market(
                market_id=r["market_id"],
                venue=self.name,
                title=r["title"],
                # Gamma gives a single price, not a book; treat it as both
                # sides (zero spread) for cross-venue comparison only.
                yes_bid=price,
                yes_ask=price,
                volume=r.get("volume", 0.0),
                raw=r,
            ))
        return out

    def get_orderbook(self, market_id: str) -> Orderbook:
        # No book access without the geoblocked CLOB API.
        return Orderbook(market_id=market_id)

    def get_balance(self) -> Balance:
        return Balance(cash=0.0)

    def get_fills(self, since: float = 0.0) -> list[Fill]:
        return []

    def place_order(self, order: Order) -> Order:
        raise VenueWriteNotSupported(_WRITE_MSG)

    def cancel(self, order_id: str) -> bool:
        raise VenueWriteNotSupported(_WRITE_MSG)
