"""Sprint 11 Part A step 4: every followed market gets a decision snapshot
(origin='startup_ritual') OR a documented skip reason."""

import pytest

from config.global_config import GlobalConfig
from core.startup_ritual import StartupRitual
from discovery.market_discovery import DiscoveredMarket
from engine.decision_maker import DecisionMaker
from store.market_memory import MarketMemory


@pytest.fixture
def memory(tmp_path):
    mem = MarketMemory(str(tmp_path / "mem.sqlite"))
    yield mem
    mem.close()


@pytest.fixture
def config():
    cfg = GlobalConfig()
    cfg.ai_enabled = False
    # Step 4 is OFF by default in production now (startup is a cheap wake-up);
    # this suite unit-tests the step's mechanics, so enable it here.
    cfg.startup_force_decisions = True
    return cfg


def _follow(memory, market_id):
    memory.upsert_market(DiscoveredMarket(
        market_id=market_id, event_ticker="E", series_ticker="KXCHESS",
        title=market_id, niche="chess",
        metadata={"player_a": "A", "market_type": "match_winner"}))
    memory.mark_following(market_id, "chess", "seed")


def _ritual(memory, config, views):
    def predict(row, niche):
        return views.get(row["market_id"])
    return StartupRitual(
        memory=memory, decision_maker=DecisionMaker(memory, config),
        niches={"chess": object()}, config=config,
        census_fn=lambda: {}, health_fn=lambda: {}, pool_fn=lambda n: [],
        predict_view_fn=predict, audit_prime_fn=lambda: {})


def test_each_followed_market_committed_or_skipped(memory, config):
    _follow(memory, "GOOD")
    _follow(memory, "WEAK")
    _follow(memory, "NONE")
    views = {
        "GOOD": {"market_id": "GOOD", "niche": "chess", "probability": 0.7,
                 "confidence": 0.4},
        # confidence below the abstain floor → commit returns None → skip.
        "WEAK": {"market_id": "WEAK", "niche": "chess", "probability": 0.55,
                 "confidence": 0.01},
        # predict view is None → skip with the insufficient-confidence reason.
        "NONE": None,
    }
    result = _ritual(memory, config, views)._step_definitive_decisions()

    made = {d["market_id"] for d in result["decisions_made"]}
    skipped = {s["market_id"] for s in result["decisions_skipped"]}
    assert made == {"GOOD"}
    assert skipped == {"WEAK", "NONE"}
    # Every followed market is accounted for (committed XOR skipped).
    assert made | skipped == {"GOOD", "WEAK", "NONE"}


def test_committed_decision_has_startup_origin(memory, config):
    _follow(memory, "GOOD")
    views = {"GOOD": {"market_id": "GOOD", "niche": "chess",
                      "probability": 0.7, "confidence": 0.4}}
    _ritual(memory, config, views)._step_definitive_decisions()
    decision = memory.get_latest_decision("GOOD")
    assert decision["origin"] == "startup_ritual"
    assert decision["direction"] == "YES"
    assert decision["probability"] == 0.7


def test_predict_failure_is_a_documented_skip(memory, config):
    _follow(memory, "BOOM")

    def predict(row, niche):
        raise RuntimeError("model blew up")

    ritual = StartupRitual(
        memory=memory, decision_maker=DecisionMaker(memory, config),
        niches={"chess": object()}, config=config,
        census_fn=lambda: {}, health_fn=lambda: {}, pool_fn=lambda n: [],
        predict_view_fn=predict, audit_prime_fn=lambda: {})
    result = ritual._step_definitive_decisions()
    assert result["decisions_made"] == []
    assert result["decisions_skipped"][0]["reason"] == "predict failed"
