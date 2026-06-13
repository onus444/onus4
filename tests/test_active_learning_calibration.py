"""Sprint 7 §4: the active-learning loop. Settlements write per-model
calibration points; the next prediction's confidence reflects the rolling
Brier and growing sample size."""

import pytest

from core.settlement_poller import SettlementPoller
from discovery.market_discovery import DiscoveredMarket
from engine.confidence import compute_confidence
from engine.prediction import Prediction
from store.ledger import Ledger
from store.market_memory import MarketMemory


@pytest.fixture
def memory():
    mem = MarketMemory(":memory:")
    yield mem
    mem.close()


@pytest.fixture
def ledger(tmp_path):
    led = Ledger(str(tmp_path / "l.sqlite"))
    yield led
    led.close()


class StubCatalog:
    def __init__(self, statuses):
        self.statuses = statuses

    def get_market_status(self, ticker):
        return self.statuses.get(ticker, {"status": "active",
                                          "outcome_yes": None})


class FakeReporter:
    def settlement(self, *a, **k):
        pass

    def learning_stored(self, *a, **k):
        pass


def test_calibration_grows_with_settlements(memory):
    # A well-calibrated run: predicted ~outcome each time → low Brier.
    for i in range(10):
        memory.record_outcome_for_calibration(
            market_id=f"M{i}", niche="chess",
            model_name="chess_tournament_winner_v2",
            market_type="tournament_winner",
            predicted_prob=0.9, ai_adjusted_prob=None, outcome_yes=True,
            subjects=["Carlsen"])
    brier, n = memory.get_model_calibration(
        "chess", "chess_tournament_winner_v2", "tournament_winner")
    assert n == 10
    assert brier == pytest.approx((0.9 - 1.0) ** 2)     # 0.01

    # That calibration feeds the confidence scorer: a proven model with a good
    # brier scores HIGHER calibration than an unproven one.
    proven = compute_confidence(required_features_present={"player_rating": True},
                                historical_brier=brier, settled_sample_size=n)
    unproven = compute_confidence(
        required_features_present={"player_rating": True},
        historical_brier=None, settled_sample_size=0)
    assert proven.calibration > unproven.calibration
    assert proven.overall > unproven.overall


def test_subject_history_is_queryable(memory):
    memory.record_outcome_for_calibration(
        "M1", "chess", "chess_tournament_winner_v2", "tournament_winner",
        predicted_prob=0.08, ai_adjusted_prob=None, outcome_yes=False,
        subjects=["Wesley So"])
    hist = memory.get_subject_history("chess", "Wesley So")
    assert len(hist) == 1
    assert hist[0]["market_id"] == "M1"
    assert hist[0]["outcome_yes"] is False


def test_settlement_poll_records_calibration(memory, ledger):
    # Full path: a recorded prediction + finalized market → a calibration row
    # the next prediction can read.
    dm = DiscoveredMarket(
        market_id="KX1", event_ticker="E", series_ticker="KXCHESSTT",
        title="Will Carlsen win Titled Tuesday?", niche="chess",
        metadata={"player_a": "Carlsen", "tournament": "Titled Tuesday",
                  "market_type": "tournament_winner"})
    memory.upsert_market(dm)
    memory.record_prediction("KX1", "chess", {"model_prob": 0.08})
    ledger.record_prediction(Prediction(
        niche="chess", market_id="KX1", venue="paper", quant_prob=0.08,
        model_name="chess_tournament_winner_v2",
        features={"market_type": "tournament_winner"}))

    SettlementPoller().poll(
        memory, ledger,
        StubCatalog({"KX1": {"status": "finalized", "outcome_yes": False}}),
        FakeReporter())

    brier, n = memory.get_model_calibration(
        "chess", "chess_tournament_winner_v2", "tournament_winner")
    assert n == 1
    assert brier == pytest.approx((0.08 - 0.0) ** 2)
    # And the subject is queryable for the AI's reasoning context.
    assert memory.get_subject_history("chess", "Carlsen")
