"""Paper venue fill simulation against injected orderbooks."""

import random

import pytest

from venues.base import (
    Order, Orderbook, OrderbookLevel, OrderStatus, OrderType, Side,
)
from venues.paper import PaperVenue


class StubOdds:
    """Injectable orderbook provider."""

    def __init__(self, book: Orderbook):
        self.book = book

    def get_markets(self):
        return []

    def get_orderbook(self, market_id):
        return self.book


def make_book(bids, asks, market_id="MKT"):
    return Orderbook(
        market_id=market_id,
        yes_bids=[OrderbookLevel(p, q) for p, q in bids],
        yes_asks=[OrderbookLevel(p, q) for p, q in asks],
    )


@pytest.fixture
def venue(config):
    book = make_book(bids=[(0.60, 50), (0.58, 100)],
                     asks=[(0.62, 30), (0.64, 100)])
    return PaperVenue(config, odds_source=StubOdds(book),
                      rng=random.Random(42))


def test_taker_yes_fills_at_ask(venue):
    order = Order(market_id="MKT", side=Side.YES, order_type=OrderType.MARKET,
                  quantity=10)
    placed = venue.place_order(order)
    assert placed.status == OrderStatus.FILLED
    fills = venue.get_fills()
    assert len(fills) == 1
    assert fills[0].price == pytest.approx(0.62)
    assert not fills[0].is_maker
    assert fills[0].fee > 0


def test_taker_walks_the_book(venue):
    order = Order(market_id="MKT", side=Side.YES, order_type=OrderType.MARKET,
                  quantity=50)
    placed = venue.place_order(order)
    assert placed.status == OrderStatus.FILLED
    fills = venue.get_fills()
    assert [f.quantity for f in fills] == [30, 20]
    assert [f.price for f in fills] == [pytest.approx(0.62), pytest.approx(0.64)]


def test_taker_no_consumes_yes_bids(venue):
    order = Order(market_id="MKT", side=Side.NO, order_type=OrderType.MARKET,
                  quantity=10)
    placed = venue.place_order(order)
    assert placed.status == OrderStatus.FILLED
    fill = venue.get_fills()[0]
    # NO bought against the 0.60 YES bid: yes-equivalent price is 0.60.
    assert fill.price == pytest.approx(0.60)
    assert fill.side == Side.NO


def test_cash_decreases_by_cost_plus_fee(venue, config):
    start = venue.get_balance().cash
    order = Order(market_id="MKT", side=Side.YES, order_type=OrderType.MARKET,
                  quantity=10)
    venue.place_order(order)
    fill = venue.get_fills()[0]
    expected = start - 10 * 0.62 - fill.fee
    assert venue.get_balance().cash == pytest.approx(expected)


def test_maker_order_rests_until_tick(venue):
    order = Order(market_id="MKT", side=Side.YES, order_type=OrderType.LIMIT,
                  quantity=10, limit_price=0.60)
    placed = venue.place_order(order)
    assert placed.status == OrderStatus.OPEN
    assert venue.get_fills() == []


def test_maker_fills_when_traded_through(config):
    """If the ask drops to/below our bid, base+adverse prob = 0.85 with a
    favorable seed → deterministic fill at maker fees."""
    book = make_book(bids=[(0.60, 50)], asks=[(0.62, 30)])
    stub = StubOdds(book)
    venue = PaperVenue(config, odds_source=stub, rng=random.Random(1))
    order = Order(market_id="MKT", side=Side.YES, order_type=OrderType.LIMIT,
                  quantity=10, limit_price=0.60)
    venue.place_order(order)
    stub.book = make_book(bids=[(0.55, 50)], asks=[(0.58, 30)])  # through us
    fills = venue.tick("MKT")
    assert len(fills) == 1
    assert fills[0].is_maker
    assert fills[0].price == pytest.approx(0.60)
    # Maker fee, not taker.
    from edge.fees import kalshi_maker_fee
    assert fills[0].fee == kalshi_maker_fee(0.60, 10)


def test_maker_away_from_touch_never_fills(config):
    book = make_book(bids=[(0.60, 50)], asks=[(0.62, 30)])
    venue = PaperVenue(config, odds_source=StubOdds(book),
                       rng=random.Random(1))
    order = Order(market_id="MKT", side=Side.YES, order_type=OrderType.LIMIT,
                  quantity=10, limit_price=0.40)   # far below the bid
    venue.place_order(order)
    for _ in range(50):
        assert venue.tick("MKT") == []


def test_maker_fill_probability_is_seeded(config):
    """Same seed → same fill sequence (tests are deterministic)."""
    def run(seed):
        book = make_book(bids=[(0.60, 50)], asks=[(0.62, 30)])
        v = PaperVenue(config, odds_source=StubOdds(book),
                       rng=random.Random(seed))
        o = Order(market_id="MKT", side=Side.YES, order_type=OrderType.LIMIT,
                  quantity=10, limit_price=0.60)
        v.place_order(o)
        return [len(v.tick("MKT")) for _ in range(10)]
    assert run(7) == run(7)


def test_settlement_pays_winners(venue):
    order = Order(market_id="MKT", side=Side.YES, order_type=OrderType.MARKET,
                  quantity=10)
    venue.place_order(order)
    cash_before = venue.get_balance().cash
    pnl = venue.settle("MKT", outcome_yes=True)
    assert venue.get_balance().cash == pytest.approx(cash_before + 10.0)
    assert pnl == pytest.approx(10 * (1 - 0.62), abs=0.01)


def test_settlement_losers_get_nothing(venue):
    order = Order(market_id="MKT", side=Side.YES, order_type=OrderType.MARKET,
                  quantity=10)
    venue.place_order(order)
    cash_before = venue.get_balance().cash
    venue.settle("MKT", outcome_yes=False)
    assert venue.get_balance().cash == pytest.approx(cash_before)


def test_cancel_open_order(venue):
    order = Order(market_id="MKT", side=Side.YES, order_type=OrderType.LIMIT,
                  quantity=10, limit_price=0.60)
    venue.place_order(order)
    assert venue.cancel(order.order_id)
    assert not venue.cancel(order.order_id)     # already gone
    assert venue.tick("MKT") == []              # canceled orders never fill
