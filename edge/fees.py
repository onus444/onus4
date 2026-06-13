"""Per-venue fee formulas. Real numbers, no hand-waving.

Kalshi (general markets, mid-2026 schedule):
    taker fee = ceil_to_cent(0.07 * contracts * P * (1 - P))
    maker fee = ceil_to_cent(0.0175 * contracts * P * (1 - P))
where P is the execution price in dollars. The quadratic P(1-P) term peaks at
P = 0.50 — which is exactly why near-coinflip taker trades are a trap: at 50c
a round trip costs ~3.5c/contract, so you must be right ~51.5%+ just to
break even before spread.

Kalshi rounds fees UP to the next cent on the total (not per contract); we
replicate that so paper P&L matches live to the penny.

Polymarket charges no protocol trading fee on most markets as of mid-2026
(liquidity is incentivized differently); modeled as zero with the structure in
place to add one. It's read-only for us anyway (see venues/polymarket.py).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable


def _ceil_to_cent(x: float) -> float:
    # Guard against float fuzz (e.g. 0.07*100*0.5*0.5 = 1.7500000000000002
    # must not round up to 1.76).
    return math.ceil(round(x, 6) * 100) / 100.0


def kalshi_taker_fee(price: float, contracts: int = 1) -> float:
    """Total taker fee in dollars for `contracts` filled at `price`."""
    if contracts <= 0:
        return 0.0
    return _ceil_to_cent(0.07 * contracts * price * (1.0 - price))


def kalshi_maker_fee(price: float, contracts: int = 1) -> float:
    """Total maker fee in dollars (≈ a quarter of taker)."""
    if contracts <= 0:
        return 0.0
    return _ceil_to_cent(0.0175 * contracts * price * (1.0 - price))


def zero_fee(price: float, contracts: int = 1) -> float:
    return 0.0


@dataclass(frozen=True)
class FeeSchedule:
    """Fee model for one venue. Functions take (price, contracts) -> $ total."""

    venue: str
    taker: Callable[[float, int], float]
    maker: Callable[[float, int], float]

    def per_contract(self, price: float, is_maker: bool) -> float:
        """Smooth (un-rounded-up) per-contract fee — what the edge engine uses
        for EV math, where cent-rounding on a hypothetical size would add
        noise. Execution paths use taker()/maker() which round like the venue.
        """
        rate = 0.0175 if is_maker else 0.07
        if self.venue in ("kalshi", "paper"):
            return rate * price * (1.0 - price)
        return self.taker(price, 1) if not is_maker else self.maker(price, 1)


KALSHI_FEES = FeeSchedule("kalshi", kalshi_taker_fee, kalshi_maker_fee)
# Paper venue mirrors Kalshi so paper results predict live results.
PAPER_FEES = FeeSchedule("paper", kalshi_taker_fee, kalshi_maker_fee)
POLYMARKET_FEES = FeeSchedule("polymarket", zero_fee, zero_fee)

VENUE_FEES: dict[str, FeeSchedule] = {
    "kalshi": KALSHI_FEES,
    "paper": PAPER_FEES,
    "polymarket": POLYMARKET_FEES,
}


def fees_for(venue: str) -> FeeSchedule:
    # Unknown venue defaults to the WORST case (Kalshi taker rates) — never
    # assume a new venue is free to trade on.
    return VENUE_FEES.get(venue, KALSHI_FEES)
