"""Paper venue — the DEFAULT execution venue.

Simulates fills against *real* orderbook data pulled from the read-only odds
sources, with Kalshi's actual fee schedule, so paper P&L is a meaningful
predictor of live P&L.

Fill model:
  * Taker (MARKET) orders walk the real book level by level and pay taker
    fees — partial fills happen when displayed size runs out.
  * Maker (LIMIT) orders rest. On each `tick(orderbook)` call they fill
    probabilistically: a base fill probability when the order is at the
    touch, boosted when the market trades *through* the price — which is
    exactly when fills are adversely selected in real life. Deliberately
    pessimistic; paper should understate edge, never flatter it.

The RNG is injectable so tests are deterministic.
"""

from __future__ import annotations

import logging
import random
import time
from typing import Optional

from config import cfg_get
from edge.fees import fees_for
from venues.base import (
    Balance, Fill, Market, Order, Orderbook, OrderStatus, OrderType, Side,
    Venue,
)

log = logging.getLogger(__name__)


class PaperVenue(Venue):
    name = "paper"

    def __init__(self, config, odds_source=None,
                 rng: random.Random | None = None) -> None:
        """`odds_source` provides get_markets()/get_orderbook(); normally a
        KalshiOddsSource so we simulate against live books."""
        self.config = config
        self.odds_source = odds_source
        self.rng = rng or random.Random()
        self.fees = fees_for("paper")
        self._cash = cfg_get(config, "paper_starting_balance", 1000.0)
        self._open_orders: dict[str, Order] = {}
        self._fills: list[Fill] = []
        # market_id -> {"yes": qty, "no": qty, "cost": $ paid in}
        self._positions: dict[str, dict] = {}

    # ----------------------------------------------------------- reads
    def get_markets(self, niche_hint: str = "") -> list[Market]:
        if self.odds_source is None:
            return []
        markets = self.odds_source.get_markets()
        # Re-badge as paper so fills/intents are attributed to this venue,
        # keeping paper and (future) live rows cleanly separable in the ledger.
        for m in markets:
            m.venue = self.name
        return markets

    def get_orderbook(self, market_id: str) -> Orderbook:
        if self.odds_source is None:
            return Orderbook(market_id=market_id)
        return self.odds_source.get_orderbook(market_id)

    def get_balance(self) -> Balance:
        exposure = sum(p["cost"] for p in self._positions.values())
        return Balance(cash=round(self._cash, 2),
                       total_exposure=round(exposure, 2))

    def get_fills(self, since: float = 0.0) -> list[Fill]:
        return [f for f in self._fills if f.filled_at >= since]

    # ----------------------------------------------------------- writes
    def place_order(self, order: Order) -> Order:
        order.venue = self.name
        if order.order_type == OrderType.MARKET:
            return self._execute_taker(order)
        if order.limit_price is None:
            order.status = OrderStatus.REJECTED
            return order
        order.status = OrderStatus.OPEN
        self._open_orders[order.order_id] = order
        log.info("paper: resting %s %s x%d @ %.2f on %s",
                 order.side.value, order.order_type.value, order.quantity,
                 order.limit_price, order.market_id)
        return order

    def cancel(self, order_id: str) -> bool:
        order = self._open_orders.pop(order_id, None)
        if order is None:
            return False
        order.status = OrderStatus.CANCELED
        return True

    # ----------------------------------------------------------- taker
    def _execute_taker(self, order: Order) -> Order:
        book = self.get_orderbook(order.market_id)
        # Buying YES consumes YES asks; buying NO consumes YES bids (selling
        # YES to a bidder == buying NO at 1 − bid).
        if order.side == Side.YES:
            levels = [(l.price, l.quantity) for l in book.yes_asks]
        else:
            levels = [(round(1.0 - l.price, 4), l.quantity) for l in book.yes_bids]

        remaining = order.quantity
        for cost, available in levels:
            if remaining <= 0:
                break
            take = min(remaining, available)
            total_cost = take * cost
            fee = self.fees.taker(cost, take)
            if total_cost + fee > self._cash:
                # Insufficient paper cash: stop filling, don't go negative.
                break
            self._record_fill(order, take, cost, fee, is_maker=False)
            remaining -= take

        order.filled_quantity = order.quantity - remaining
        if order.filled_quantity == 0:
            order.status = OrderStatus.REJECTED
        elif remaining > 0:
            order.status = OrderStatus.PARTIALLY_FILLED
        else:
            order.status = OrderStatus.FILLED
        return order

    # ----------------------------------------------------------- maker
    def tick(self, market_id: str, orderbook: Orderbook | None = None) -> list[Fill]:
        """Advance the maker-fill simulation for one market. Call with a
        fresh orderbook each scan cycle."""
        book = orderbook or self.get_orderbook(market_id)
        base_p = cfg_get(self.config, "paper_maker_fill_prob", 0.35)
        adverse_boost = cfg_get(self.config, "paper_maker_adverse_selection", 0.5)
        new_fills: list[Fill] = []

        for order in list(self._open_orders.values()):
            if order.market_id != market_id:
                continue
            # Our YES-book price and the relevant opposing touch.
            if order.side == Side.YES:
                # We bid for YES at limit_price; we'd fill if sellers hit us.
                touch = book.best_ask
                cost = order.limit_price
                traded_through = touch is not None and touch <= order.limit_price
                at_touch = book.best_bid is not None and order.limit_price >= book.best_bid
            else:
                # We offer YES at limit_price (buying NO at 1 − limit_price).
                touch = book.best_bid
                cost = round(1.0 - order.limit_price, 4)
                traded_through = touch is not None and touch >= order.limit_price
                at_touch = book.best_ask is not None and order.limit_price <= book.best_ask

            if traded_through:
                # Market moved through our price: we definitely fill, and by
                # definition we filled on the wrong side of the move.
                p_fill = min(1.0, base_p + adverse_boost)
            elif at_touch:
                p_fill = base_p
            else:
                continue

            if self.rng.random() < p_fill:
                fee = self.fees.maker(cost, order.quantity)
                total_cost = order.quantity * cost
                if total_cost + fee > self._cash:
                    continue
                fill = self._record_fill(order, order.quantity, cost, fee,
                                         is_maker=True)
                new_fills.append(fill)
                order.status = OrderStatus.FILLED
                order.filled_quantity = order.quantity
                self._open_orders.pop(order.order_id, None)
        return new_fills

    # ----------------------------------------------------------- settle
    def settle(self, market_id: str, outcome_yes: bool) -> float:
        """Resolve a market: pay out winning contracts, zero the position.
        Returns realized P&L for the position (payout − cost)."""
        pos = self._positions.pop(market_id, None)
        if pos is None:
            return 0.0
        payout = pos["yes"] * (1.0 if outcome_yes else 0.0) \
            + pos["no"] * (0.0 if outcome_yes else 1.0)
        self._cash += payout
        return round(payout - pos["cost"], 2)

    # ----------------------------------------------------------- helpers
    def _record_fill(self, order: Order, qty: int, cost: float, fee: float,
                     is_maker: bool) -> Fill:
        self._cash -= qty * cost + fee
        pos = self._positions.setdefault(order.market_id,
                                         {"yes": 0, "no": 0, "cost": 0.0})
        pos[order.side.value] += qty
        pos["cost"] += qty * cost
        # Fill.price is the YES-equivalent price by convention.
        yes_price = cost if order.side == Side.YES else round(1.0 - cost, 4)
        fill = Fill(
            order_id=order.order_id,
            market_id=order.market_id,
            side=order.side,
            quantity=qty,
            price=yes_price,
            fee=fee,
            is_maker=is_maker,
            venue=self.name,
        )
        self._fills.append(fill)
        log.info("paper: FILL %s x%d @ %.2f (yes-eq) fee %.2f %s on %s",
                 order.side.value, qty, cost, fee,
                 "maker" if is_maker else "taker", order.market_id)
        return fill
