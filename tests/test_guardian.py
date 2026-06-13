"""Guardian gates: every one must fail closed."""

import pathlib
import time

import pytest

from core.guardian import Guardian
from edge.edge_engine import BetIntent
from edge.sizing import SizeResult
from engine.prediction import AIAdjustment, Prediction
from venues.base import Fill, OrderType, Side


def make_intent(stake=5.0, market_id="MKT", niche="chess"):
    return BetIntent(
        intent_id="i1", prediction_id="p1", niche=niche, market_id=market_id,
        venue="paper", side=Side.YES, order_type=OrderType.LIMIT,
        limit_price=0.6, contracts=10, stake_usd=stake, model_prob=0.7,
        market_implied_prob=0.6, expected_value_per_contract=0.05,
        expected_edge=0.05, fee_per_contract=0.004,
        sizing=SizeResult(10, stake, 0.01, 0.1),
    )


def make_prediction(data_age=0.0):
    return Prediction(niche="chess", market_id="MKT", venue="paper",
                      quant_prob=0.7, model_name="test",
                      data_as_of=time.time() - data_age)


@pytest.fixture
def guardian(config, ledger):
    return Guardian(config, ledger)


def test_clean_intent_approved(guardian):
    d = guardian.approve(make_intent(), make_prediction(), venue_is_live=False)
    assert d.approved


def test_kill_switch_blocks_everything(guardian, config):
    pathlib.Path(config.kill_switch_file).touch()
    d = guardian.approve(make_intent(), make_prediction(), venue_is_live=False)
    assert not d.approved
    assert "kill_switch_active" in d.reasons


def test_live_gate_closed_by_default(guardian):
    """The single most important test in the repo: with default config and
    no env var, nothing reaches a live venue."""
    d = guardian.approve(make_intent(), make_prediction(), venue_is_live=True)
    assert not d.approved
    assert "live_trading_gate_closed" in d.reasons


def test_live_gate_needs_both_config_and_env(guardian, config, monkeypatch):
    config.live_trading_enabled = True          # config alone is not enough
    assert not guardian.live_allowed()
    monkeypatch.setenv("LIVE_TRADING", "true")   # env alone is not enough
    config.live_trading_enabled = False
    assert not guardian.live_allowed()
    config.live_trading_enabled = True           # both → open
    assert guardian.live_allowed()


def test_paper_unaffected_by_live_gate(guardian):
    d = guardian.approve(make_intent(), make_prediction(), venue_is_live=False)
    assert d.approved


def test_stale_data_halt(guardian, config):
    config.max_data_age_seconds = 60
    d = guardian.approve(make_intent(), make_prediction(data_age=3600),
                         venue_is_live=False)
    assert not d.approved
    assert any(r.startswith("stale_data") for r in d.reasons)


def test_ai_veto_respected(guardian):
    p = make_prediction()
    p.ai_adjustment = AIAdjustment(requested_prob=None, applied_prob=0.7,
                                   vetoed=True, rationale="player withdrew")
    d = guardian.approve(make_intent(), p, venue_is_live=False)
    assert not d.approved
    assert any(r.startswith("ai_veto") for r in d.reasons)


def _record_loss(ledger, amount, market_id="LOSS"):
    """Settled YES fill that lost `amount` dollars."""
    contracts = max(1, int(amount / 0.5))
    ledger.record_fill(Fill(order_id="o", market_id=market_id, side=Side.YES,
                            quantity=contracts, price=0.5, fee=0.0,
                            is_maker=True, venue="paper"))
    ledger.record_outcome(market_id, "paper", outcome_yes=False)


def test_daily_loss_cap_trips_breaker(guardian, config, ledger):
    config.max_daily_loss = 10.0
    _record_loss(ledger, 20.0)
    d = guardian.approve(make_intent(), make_prediction(), venue_is_live=False)
    assert not d.approved
    assert "daily_loss_cap_hit" in d.reasons
    assert guardian.status()["circuit_breaker_latched"]
    # Latch persists even for the next intent...
    d2 = guardian.approve(make_intent(), make_prediction(), venue_is_live=False)
    assert not d2.approved
    # ...until a deliberate manual reset.
    guardian.reset_breaker()
    assert not guardian.status()["circuit_breaker_latched"]


def test_circuit_breaker_at_80_percent(guardian, config, ledger):
    config.max_daily_loss = 10.0
    config.circuit_breaker_fraction = 0.8
    _record_loss(ledger, 9.0)   # 90% of cap: above breaker, below cap
    d = guardian.approve(make_intent(), make_prediction(), venue_is_live=False)
    assert not d.approved
    assert "circuit_breaker_threshold" in d.reasons
    # Not latched (cap itself not hit) — recovers if P&L recovers.
    assert not guardian.status()["circuit_breaker_latched"]


def test_market_exposure_cap(guardian, config, ledger):
    config.max_exposure_per_market = 10.0
    # Open (unsettled) position worth $8 in this market.
    ledger.record_fill(Fill(order_id="o", market_id="MKT", side=Side.YES,
                            quantity=16, price=0.5, fee=0.0, is_maker=True,
                            venue="paper"))
    d = guardian.approve(make_intent(stake=5.0), make_prediction(),
                         venue_is_live=False)
    assert not d.approved
    assert "market_exposure_cap" in d.reasons


def test_remaining_market_capacity(guardian, config, ledger):
    config.max_exposure_per_market = 10.0
    assert guardian.remaining_market_capacity("MKT") == 10.0
    ledger.record_fill(Fill(order_id="o", market_id="MKT", side=Side.YES,
                            quantity=8, price=0.5, fee=0.0, is_maker=True,
                            venue="paper"))
    assert guardian.remaining_market_capacity("MKT") == pytest.approx(6.0)
