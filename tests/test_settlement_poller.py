"""SettlementPoller: a finalized Kalshi market triggers outcome recording,
memory settlement, and learning extraction. No network — the catalog status
lookup is stubbed."""

import pytest

from core.settlement_poller import SettlementPoller
from discovery.market_discovery import DiscoveredMarket
from store.ledger import Ledger
from store.market_memory import MarketMemory


class StubCatalog:
    """Returns canned per-market status; records which tickers were polled."""

    def __init__(self, statuses):
        self.statuses = statuses    # ticker -> {"status", "outcome_yes"}
        self.polled = []

    def get_market_status(self, ticker):
        self.polled.append(ticker)
        return self.statuses.get(
            ticker, {"status": "active", "outcome_yes": None})


class FakeReporter:
    def __init__(self):
        self.settlements = []
        self.learnings = []

    def settlement(self, niche, market_id, outcome_yes, pnl, prediction_prob,
                   title="", calibration=None, learning=None, decision=None,
                   labels=None, bet_type=None):
        self.settlements.append((niche, market_id, outcome_yes))

    def learning_stored(self, niche, learning):
        self.learnings.append((niche, learning))


def _dm(market_id, player_a="Carlsen"):
    return DiscoveredMarket(
        market_id=market_id, event_ticker="KXCHESSTT-EVT",
        series_ticker="KXCHESSTT", title=f"Will {player_a} win?",
        niche="chess", closes_at="", yes_bid=0.5, yes_ask=0.55, volume=100,
        category="Chess",
        metadata={"player_a": player_a, "tournament": "Titled Tuesday"})


@pytest.fixture
def memory():
    mem = MarketMemory(":memory:")
    yield mem
    mem.close()


@pytest.fixture
def ledger(tmp_path):
    led = Ledger(str(tmp_path / "ledger.sqlite"))
    yield led
    led.close()


def test_finalized_market_is_settled(memory, ledger):
    memory.upsert_market(_dm("M1"))
    memory.record_prediction("M1", "chess", {"model_prob": 0.7})
    catalog = StubCatalog({"M1": {"status": "finalized", "outcome_yes": True}})
    reporter = FakeReporter()

    n = SettlementPoller().poll(memory, ledger, catalog, reporter)

    assert n == 1
    assert reporter.settlements == [("chess", "M1", True)]
    # Memory now shows it settled, outcome recorded in the ledger.
    assert memory.get_unsettled_markets("chess") == []
    assert ledger._query("SELECT outcome_yes FROM outcomes WHERE market_id='M1'"
                         )[0]["outcome_yes"] == 1


def test_active_market_is_left_alone(memory, ledger):
    memory.upsert_market(_dm("M1"))
    memory.record_prediction("M1", "chess", {"model_prob": 0.7})
    catalog = StubCatalog({"M1": {"status": "active", "outcome_yes": None}})
    reporter = FakeReporter()

    n = SettlementPoller().poll(memory, ledger, catalog, reporter)

    assert n == 0
    assert len(memory.get_unsettled_markets("chess")) == 1


def test_poll_is_idempotent(memory, ledger):
    memory.upsert_market(_dm("M1"))
    memory.record_prediction("M1", "chess", {"model_prob": 0.7})
    catalog = StubCatalog({"M1": {"status": "finalized", "outcome_yes": False}})
    reporter = FakeReporter()
    poller = SettlementPoller()

    assert poller.poll(memory, ledger, catalog, reporter) == 1
    # Second pass: already settled, nothing left to poll.
    assert poller.poll(memory, ledger, catalog, reporter) == 0


def test_only_predicted_markets_polled(memory, ledger):
    memory.upsert_market(_dm("M1"))   # predicted
    memory.upsert_market(_dm("M2"))   # discovered, never predicted
    memory.record_prediction("M1", "chess", {"model_prob": 0.6})
    catalog = StubCatalog({
        "M1": {"status": "finalized", "outcome_yes": True},
        "M2": {"status": "finalized", "outcome_yes": True},
    })
    SettlementPoller().poll(memory, ledger, catalog, FakeReporter())
    assert catalog.polled == ["M1"]   # M2 never checked (we didn't bet it)


def test_settlement_triggers_learning_extraction(memory, ledger):
    # Enough settled-this-poll Carlsen markets to clear min_sample → a learning
    # is extracted and reported.
    statuses = {}
    for i in range(6):
        mid = f"C{i}"
        memory.upsert_market(_dm(mid, player_a="Carlsen"))
        memory.record_prediction(mid, "chess",
                                 {"model_prob": 0.6, "implied_prob": 0.6})
        statuses[mid] = {"status": "finalized", "outcome_yes": (i < 5)}
    reporter = FakeReporter()

    n = SettlementPoller().poll(memory, ledger, StubCatalog(statuses), reporter,
                                min_sample=5, min_confidence=0.6)

    assert n == 6
    assert reporter.learnings   # at least one learning posted to Discord
    assert any(l["learning_type"] == "player_strength"
               for _, l in reporter.learnings)
