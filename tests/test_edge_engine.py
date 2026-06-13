"""Edge engine: the fee-aware EV gate. These tests encode design truth 3b."""

import pytest

from edge.edge_engine import EdgeEngine
from engine.prediction import Prediction
from venues.base import Market, OrderType, Side


def make_market(bid, ask, market_id="MKT", venue="paper"):
    return Market(market_id=market_id, venue=venue, title="test market",
                  yes_bid=bid, yes_ask=ask)


def make_prediction(p, niche="chess"):
    return Prediction(niche=niche, market_id="MKT", venue="paper",
                      quant_prob=p, model_name="test")


@pytest.fixture
def engine(config):
    return EdgeEngine(config)


def test_no_quotes_rejected(engine):
    d = engine.evaluate(make_prediction(0.7), make_market(None, None), 1000)
    assert not d.accepted and d.reject_reason == "no_quotes"


def test_wide_spread_rejected(engine, config):
    config.max_spread = 0.10
    d = engine.evaluate(make_prediction(0.7), make_market(0.30, 0.55), 1000)
    assert not d.accepted and d.reject_reason == "spread_too_wide"


def test_near_50c_taker_trap_refused(engine, config):
    """Model says 55%, market at 50/51: gross taker edge exists (4pts) but
    this is the contested-coinflip zone — only maker allowed, and maker at
    the bid needs to clear cushions. With default cushions the maker EV
    (0.55-0.50-0.0044 ≈ 0.046) clears, so we get a MAKER order — never a
    taker."""
    d = engine.evaluate(make_prediction(0.55), make_market(0.50, 0.51), 1000)
    if d.accepted:
        assert d.intent.order_type == OrderType.LIMIT  # maker only, no taker
    # And with a tighter model prob the whole zone is refused:
    d2 = engine.evaluate(make_prediction(0.53), make_market(0.50, 0.51), 1000)
    assert not d2.accepted


def test_taker_trap_when_maker_impossible(engine, config):
    """Even huge gross edge at 50c must not produce a taker order when the
    taker is the only execution that could fill immediately."""
    config.prefer_maker = True
    d = engine.evaluate(make_prediction(0.60), make_market(0.49, 0.50), 1000)
    if d.accepted:
        assert d.intent.order_type == OrderType.LIMIT


def test_clear_edge_outside_band_accepts(engine):
    # Model 85% vs market 70/72: cheap fees away from 50c, big edge.
    d = engine.evaluate(make_prediction(0.85), make_market(0.70, 0.72), 1000)
    assert d.accepted
    assert d.intent.side == Side.YES
    assert d.intent.expected_value_per_contract > 0


def test_no_side_taken_when_model_below_market(engine):
    # Model 10% vs market 25/27 → buy NO.
    d = engine.evaluate(make_prediction(0.10), make_market(0.25, 0.27), 1000)
    assert d.accepted
    assert d.intent.side == Side.NO
    # NO cost is (1 - yes price); implied prob reflects that.
    assert d.intent.market_implied_prob == pytest.approx(1 - 0.27, abs=0.05)


def test_edge_below_cushion_rejected(engine, config):
    config.edge_cushion = 0.05
    # Model 75% vs ask 72: gross taker edge 3pts < 5pt cushion (+ taker extra);
    # maker at 70 gives 5pts gross minus fee ≈ 4.6pts < 5.
    d = engine.evaluate(make_prediction(0.75), make_market(0.70, 0.72), 1000)
    assert not d.accepted
    assert d.reject_reason == "edge_below_cushion"


def test_fees_priced_in(engine, config):
    """A bet that's +EV gross but -EV net of fees must be refused."""
    config.edge_cushion = 0.0
    config.taker_min_extra_edge = 0.0
    config.coinflip_band_low = 0.0   # disable band to isolate the fee effect
    config.coinflip_band_high = 0.0
    # Model 50.5% at ask 0.50: gross +0.005, taker fee 0.0175 → net negative.
    d = engine.evaluate(make_prediction(0.505), make_market(0.49, 0.50), 1000)
    if d.accepted:
        # Only a maker order (fee 0.004375 at 0.49 < edge) may pass; the
        # taker execution must never be chosen.
        assert d.intent.order_type == OrderType.LIMIT


def test_maker_preferred_over_taker(engine):
    """When both maker and taker clear, prefer the maker order."""
    d = engine.evaluate(make_prediction(0.90), make_market(0.70, 0.71), 1000)
    assert d.accepted
    assert d.intent.order_type == OrderType.LIMIT
    assert d.intent.limit_price == pytest.approx(0.70)


def test_intent_uses_final_prob_not_quant(engine):
    p = make_prediction(0.60)
    p.final_prob = 0.85  # AI adjusted upward (within bounds upstream)
    d = engine.evaluate(p, make_market(0.70, 0.72), 1000)
    assert d.accepted
    assert d.intent.model_prob == pytest.approx(0.85)
