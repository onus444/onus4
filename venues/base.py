"""Venue abstraction + the shared market microstructure domain models.

Design note: Market/Orderbook/Order/Fill live here (rather than in a separate
models module) because they are venue-layer concepts — every other layer that
touches them (niches declaring interest, edge engine pricing, paper fills)
is ultimately speaking the venue's language. Keeping them next to the Venue
ABC keeps the plugin boundary self-describing: implementing a new venue means
producing and consuming exactly these types.

All prices are YES-side probabilities in [0, 1] dollars-per-contract
(Kalshi-style binary contracts that pay $1). NO-side economics are derived
as (1 - yes_price) so niches and the edge engine never juggle two books.
"""

from __future__ import annotations

import abc
import enum
import time
import uuid
from dataclasses import dataclass, field
from typing import Optional


class Side(enum.Enum):
    YES = "yes"
    NO = "no"


class OrderType(enum.Enum):
    # LIMIT orders rest (maker); MARKET orders cross the spread (taker).
    LIMIT = "limit"
    MARKET = "market"


class OrderStatus(enum.Enum):
    PENDING = "pending"
    OPEN = "open"
    FILLED = "filled"
    PARTIALLY_FILLED = "partially_filled"
    CANCELED = "canceled"
    REJECTED = "rejected"


@dataclass
class Market:
    """A single binary prediction market, normalized across venues."""

    market_id: str                  # venue-native id (e.g. Kalshi ticker)
    venue: str
    title: str
    niche_hint: str = ""            # free-text category from the venue
    yes_bid: Optional[float] = None
    yes_ask: Optional[float] = None
    volume: float = 0.0
    open_interest: float = 0.0
    close_time: Optional[float] = None      # unix epoch
    resolved: bool = False
    outcome: Optional[bool] = None          # True = YES settled, when resolved
    raw: dict = field(default_factory=dict)

    @property
    def mid(self) -> Optional[float]:
        if self.yes_bid is None or self.yes_ask is None:
            return None
        return (self.yes_bid + self.yes_ask) / 2.0

    @property
    def spread(self) -> Optional[float]:
        if self.yes_bid is None or self.yes_ask is None:
            return None
        return self.yes_ask - self.yes_bid


@dataclass
class OrderbookLevel:
    price: float        # YES price
    quantity: int       # contracts


@dataclass
class Orderbook:
    market_id: str
    yes_bids: list[OrderbookLevel] = field(default_factory=list)  # best first
    yes_asks: list[OrderbookLevel] = field(default_factory=list)  # best first
    fetched_at: float = field(default_factory=time.time)

    @property
    def best_bid(self) -> Optional[float]:
        return self.yes_bids[0].price if self.yes_bids else None

    @property
    def best_ask(self) -> Optional[float]:
        return self.yes_asks[0].price if self.yes_asks else None


@dataclass
class Order:
    market_id: str
    side: Side
    order_type: OrderType
    quantity: int
    limit_price: Optional[float] = None     # YES-equivalent price
    order_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    status: OrderStatus = OrderStatus.PENDING
    filled_quantity: int = 0
    created_at: float = field(default_factory=time.time)
    venue: str = ""
    bet_intent_id: Optional[str] = None     # provenance back to the edge engine


@dataclass
class Fill:
    order_id: str
    market_id: str
    side: Side
    quantity: int
    price: float                            # YES-equivalent execution price
    fee: float                              # dollars, total for this fill
    is_maker: bool
    fill_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    filled_at: float = field(default_factory=time.time)
    venue: str = ""


@dataclass
class Balance:
    cash: float
    total_exposure: float = 0.0


class VenueWriteNotSupported(RuntimeError):
    """Raised by read-only venues when a write method is called."""


class Venue(abc.ABC):
    """Plugin boundary for execution venues.

    Implementations must be safe to construct without credentials (reads may
    work unauthenticated); write methods may raise until configured. Nothing
    here enforces the live-trading gate — that is Guardian's job, and the
    orchestrator never calls place_order without a Guardian approval.
    """

    name: str = "abstract"

    @abc.abstractmethod
    def get_markets(self, niche_hint: str = "") -> list[Market]:
        ...

    @abc.abstractmethod
    def get_orderbook(self, market_id: str) -> Orderbook:
        ...

    @abc.abstractmethod
    def place_order(self, order: Order) -> Order:
        ...

    @abc.abstractmethod
    def cancel(self, order_id: str) -> bool:
        ...

    @abc.abstractmethod
    def get_fills(self, since: float = 0.0) -> list[Fill]:
        ...

    @abc.abstractmethod
    def get_balance(self) -> Balance:
        ...

    def is_live(self) -> bool:
        """True only for venues that move real money."""
        return False
