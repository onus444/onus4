"""Sprint 11 Part D: the refined decision-refresh cadence. The first refresh
after a startup-committed decision comes sooner (4h) than steady state (24h); an
auditor high-severity suggestion on a market forces a refresh."""

import time

import pytest

from config.global_config import GlobalConfig
from engine.decision_maker import DecisionMaker
from store.market_memory import MarketMemory


def _iso_ago(hours):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ",
                         time.gmtime(time.time() - hours * 3600.0))


@pytest.fixture
def memory(tmp_path):
    mem = MarketMemory(str(tmp_path / "mem.sqlite"))
    yield mem
    mem.close()


@pytest.fixture
def config():
    cfg = GlobalConfig()
    cfg.decision_refresh_initial_post_startup_hours = 4
    cfg.decision_refresh_steady_state_hours = 24
    cfg.decision_refresh_delta = 0.05
    return cfg


def _commit(memory, market_id, prob, origin, decided_hours_ago):
    decision_id = memory.record_decision(
        market_id=market_id, niche="chess", direction="YES" if prob > 0.5 else "NO",
        probability=prob, confidence=0.4, origin=origin)
    # Backdate decided_at so the age math triggers.
    with memory._lock:
        memory._conn.execute(
            "UPDATE market_decisions SET decided_at=? WHERE decision_id=?",
            (_iso_ago(decided_hours_ago), decision_id))
        memory._conn.commit()


def test_no_prior_decision_commits(memory, config):
    dm = DecisionMaker(memory, config)
    assert dm.should_make_decision("M1", {"confidence": 0.3, "probability": 0.6})


def test_post_startup_refresh_after_4h(memory, config):
    _commit(memory, "M1", 0.6, "startup_ritual", decided_hours_ago=5)
    dm = DecisionMaker(memory, config)
    # A startup decision >= 4h old refreshes promptly even with an unchanged prob.
    assert dm.should_make_decision("M1", {"confidence": 0.3, "probability": 0.6})


def test_post_startup_not_yet_4h(memory, config):
    _commit(memory, "M1", 0.6, "startup_ritual", decided_hours_ago=2)
    dm = DecisionMaker(memory, config)
    assert not dm.should_make_decision("M1",
                                       {"confidence": 0.3, "probability": 0.6})


def test_steady_state_refresh_needs_24h_and_delta(memory, config):
    _commit(memory, "M1", 0.60, "scheduled", decided_hours_ago=30)
    dm = DecisionMaker(memory, config)
    # 30h old but the probability moved >= delta → refresh.
    assert dm.should_make_decision("M1", {"confidence": 0.3, "probability": 0.70})
    # Same age but the probability barely moved → no refresh.
    assert not dm.should_make_decision("M1",
                                       {"confidence": 0.3, "probability": 0.61})


def test_steady_state_not_yet_24h(memory, config):
    _commit(memory, "M1", 0.60, "scheduled", decided_hours_ago=10)
    dm = DecisionMaker(memory, config)
    assert not dm.should_make_decision("M1",
                                       {"confidence": 0.3, "probability": 0.90})


def test_auditor_flag_forces_refresh(memory, config):
    _commit(memory, "M1", 0.60, "scheduled", decided_hours_ago=2)
    dm = DecisionMaker(memory, config)
    # No flag yet, recent decision, unchanged prob → no refresh.
    assert not dm.should_make_decision("M1",
                                       {"confidence": 0.3, "probability": 0.60})

    # A high-severity open suggestion citing this market in the last hour.
    from audit.suggestion import Suggestion
    s = Suggestion.create(category="code", severity=5,
                          title="upstream bug affecting M1",
                          description="d", evidence_markets=["M1"])
    s.first_seen_at = s.last_seen_at = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                     time.gmtime())
    memory.upsert_suggestion(s)
    assert dm.should_make_decision("M1",
                                   {"confidence": 0.3, "probability": 0.60})
