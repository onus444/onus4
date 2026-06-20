"""Sprint 10 §A: settlement fills in the resolution fields of every decision a
market carried — Brier/log-loss math and the multi-decision history."""

import math

import pytest

from core.settlement_poller import SettlementPoller
from store.ledger import Ledger
from store.market_memory import MarketMemory


@pytest.fixture
def memory():
    mem = MarketMemory(":memory:")
    yield mem
    mem.close()


def _decide(memory, market_id, direction, probability, confidence=0.3):
    return memory.record_decision(
        market_id=market_id, niche="chess", direction=direction,
        probability=probability, confidence=confidence,
        quant_prob=probability, quant_model="m_v1", evidence_used=["x"])


# ----------------------------------------------------------------- math
def test_resolve_sets_brier_and_logloss(memory):
    _decide(memory, "KX-1", "YES", 0.62)
    resolved = memory.resolve_decisions("KX-1", outcome_yes=True)
    assert len(resolved) == 1
    d = memory.get_latest_decision("KX-1")
    assert d["resolved_outcome"] == "YES"
    assert d["correct"] is True
    assert d["brier_contribution"] == pytest.approx((0.62 - 1.0) ** 2, abs=1e-6)
    assert d["log_loss_contribution"] == pytest.approx(-math.log(0.62), abs=1e-5)


def test_wrong_directional_call_marked_incorrect(memory):
    _decide(memory, "KX-1", "YES", 0.62)
    memory.resolve_decisions("KX-1", outcome_yes=False)
    d = memory.get_latest_decision("KX-1")
    assert d["correct"] is False
    assert d["brier_contribution"] == pytest.approx(0.62 ** 2, abs=1e-6)


def test_no_direction_correct_when_outcome_no(memory):
    _decide(memory, "KX-1", "NO", 0.30)
    memory.resolve_decisions("KX-1", outcome_yes=False)
    assert memory.get_latest_decision("KX-1")["correct"] is True


# ------------------------------------------------------ multiple decisions
def test_all_decisions_on_market_get_resolved(memory):
    """A market called right on day 1 and wrong on day 3 keeps BOTH calls."""
    d1 = _decide(memory, "KX-1", "YES", 0.55)   # correct (outcome YES)
    d2 = _decide(memory, "KX-1", "NO", 0.40)    # wrong
    resolved = memory.resolve_decisions("KX-1", outcome_yes=True)
    assert len(resolved) == 2
    rows = {r["decision_id"]: r for r in memory.get_decisions_for_market("KX-1")}
    assert rows[d1]["correct"] is True
    assert rows[d2]["correct"] is False
    # All resolved.
    assert all(r["resolved_at"] is not None for r in rows.values())


def test_resolution_is_idempotent(memory):
    _decide(memory, "KX-1", "YES", 0.62)
    memory.resolve_decisions("KX-1", outcome_yes=True)
    # A second resolution touches nothing already resolved.
    second = memory.resolve_decisions("KX-1", outcome_yes=True)
    assert second == []


# ----------------------------------------------- end-to-end via the poller
class _StubCatalog:
    def get_market_status(self, ticker):
        return {"status": "finalized", "outcome_yes": True}


class _StubReporter:
    def __init__(self):
        self.settlements = []

    def settlement(self, niche, market_id, outcome_yes, pnl, prediction_prob,
                   title="", calibration=None, learning=None, decision=None,
                   labels=None, bet_type=None):
        self.settlements.append({"market_id": market_id, "decision": decision})

    def learning_stored(self, *a, **k):
        pass


def test_settlement_poller_resolves_decisions(memory, tmp_path):
    from discovery.market_discovery import DiscoveredMarket
    led = Ledger(str(tmp_path / "led.sqlite"))
    dm = DiscoveredMarket(market_id="KX-1", event_ticker="E", series_ticker="S",
                          title="Carlsen vs Naka", niche="chess",
                          metadata={"player_a": "Carlsen"})
    memory.upsert_market(dm)
    memory.record_prediction("KX-1", "chess", {"model_prob": 0.6,
                                               "ai_adjusted_prob": 0.62})
    _decide(memory, "KX-1", "YES", 0.62)

    reporter = _StubReporter()
    n = SettlementPoller().poll(memory, led, _StubCatalog(), reporter)
    assert n == 1
    d = memory.get_latest_decision("KX-1")
    assert d["correct"] is True
    # The embed carried the bot's call.
    assert reporter.settlements[0]["decision"]["direction"] == "YES"
    led.close()
