"""Sprint 10 §A: DecisionMaker — when to snapshot a decision, the abstain band,
and the committed snapshot's shape."""

import time

import pytest

from config.global_config import GlobalConfig
from engine.decision_maker import DecisionMaker
from store.market_memory import MarketMemory


@pytest.fixture
def memory():
    mem = MarketMemory(":memory:")
    yield mem
    mem.close()


@pytest.fixture
def maker(memory):
    return DecisionMaker(memory, GlobalConfig())


def _pred(market_id="KX-1", niche="chess", probability=0.62, confidence=0.30,
          evidence=None, decline="", feature_completeness=None):
    components = {"overall": confidence}
    if feature_completeness is not None:
        components["feature_completeness"] = feature_completeness
    return {
        "market_id": market_id, "niche": niche, "probability": probability,
        "confidence": confidence, "quant_prob": 0.58, "quant_model": "m_v1",
        "ai_adjusted_prob": probability, "ai_confidence": 0.4,
        "ai_reasoning": "carlsen underpriced",
        "evidence_used": evidence if evidence is not None else ["blitz 2882"],
        "data_wishlist": [], "web_search_calls": [],
        "confidence_components": components, "implied_prob": 0.5,
        "decline_reason": decline,
    }


def _market(market_id="KX-1"):
    return {"market_id": market_id, "niche": "chess", "volume": 1200,
            "yes_bid": 0.60, "yes_ask": 0.64}


# ------------------------------------------------------- should_make_decision
def test_first_decision_triggers_above_min_confidence(maker):
    assert maker.should_make_decision("KX-1", _pred(confidence=0.30)) is True


def test_first_decision_below_min_confidence_does_not_trigger(maker):
    # Below the abstain floor (0.05) — nothing to commit.
    assert maker.should_make_decision("KX-1", _pred(confidence=0.02)) is False


def test_decline_reason_never_triggers(maker):
    p = _pred(confidence=0.5, decline="map_market_no_model")
    assert maker.should_make_decision("KX-1", p) is False


def test_no_retrigger_right_after_a_decision(maker):
    maker.commit_decision(_market(), _pred(probability=0.62))
    # Same market, fresh decision exists, small move → no new decision.
    assert maker.should_make_decision("KX-1", _pred(probability=0.63)) is False


def test_refresh_triggers_after_window_and_delta(maker, memory):
    did = maker.commit_decision(_market(), _pred(probability=0.62))
    assert did is not None
    # Backdate the decision ~30h so the refresh window (24h) has elapsed.
    old = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                        time.gmtime(time.time() - 30 * 3600))
    memory._execute("UPDATE market_decisions SET decided_at=? WHERE decision_id=?",
                    (old, did))
    # Big enough move (>= 0.05) → refresh.
    assert maker.should_make_decision("KX-1", _pred(probability=0.70)) is True
    # Too small a move → no refresh even after the window.
    assert maker.should_make_decision("KX-1", _pred(probability=0.63)) is False


def test_feature_completeness_jump_triggers_refresh(maker):
    # A far-out follow committed with sparse features (no starters yet)...
    maker.commit_decision(_market(), _pred(probability=0.62,
                                           feature_completeness=0.40))
    # ...then the starters/weather post: completeness jumps >= 0.20. Refresh
    # promptly even with only a small probability move and inside the window.
    p = _pred(probability=0.63, feature_completeness=0.75)
    assert maker.should_make_decision("KX-1", p) is True


def test_small_feature_change_does_not_trigger(maker):
    maker.commit_decision(_market(), _pred(probability=0.62,
                                           feature_completeness=0.40))
    # A minor completeness change (< 0.20) and small prob move → no refresh.
    p = _pred(probability=0.63, feature_completeness=0.50)
    assert maker.should_make_decision("KX-1", p) is False


def test_new_evidence_triggers_refresh(maker):
    maker.commit_decision(_market(), _pred(evidence=["blitz 2882"]))
    # Same probability, but a new cited fact → materially changed reasoning.
    p = _pred(probability=0.62, evidence=["blitz 2882", "opponent withdrew"])
    assert maker.should_make_decision("KX-1", p) is True


# ------------------------------------------------------------ commit_decision
def test_commit_writes_snapshot(maker, memory):
    did = maker.commit_decision(_market(), _pred(probability=0.62,
                                                 confidence=0.30))
    assert isinstance(did, int)
    rows = memory.get_decisions_for_market("KX-1")
    assert len(rows) == 1
    d = rows[0]
    assert d["direction"] == "YES"
    assert d["probability"] == 0.62
    assert d["confidence"] == 0.30
    assert d["quant_model"] == "m_v1"
    assert d["evidence_used"] == ["blitz 2882"]
    assert d["market_state"]["yes_bid"] == 0.60
    assert d["resolved_at"] is None


def test_commit_direction_no_below_half(maker, memory):
    maker.commit_decision(_market(), _pred(probability=0.30))
    assert memory.get_latest_decision("KX-1")["direction"] == "NO"


def test_commit_abstains_below_floor(maker, memory):
    assert maker.commit_decision(_market(), _pred(confidence=0.01)) is None
    assert memory.get_decisions_for_market("KX-1") == []


def test_commit_abstains_on_decline(maker, memory):
    p = _pred(confidence=0.5, decline="map_market_no_model")
    assert maker.commit_decision(_market(), p) is None
    assert memory.get_decisions_for_market("KX-1") == []
