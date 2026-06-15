"""Sprint 11 Part A step 3: portfolio reassessment. Declined and below-threshold
follows are dropped; vanished follows are dropped; high-scoring un-followed
candidates are promoted up to max-N."""

import pytest

from config.global_config import GlobalConfig
from core.startup_ritual import StartupRitual
from discovery.market_discovery import DiscoveredMarket
from discovery.market_prioritizer import ScoredMarket
from engine.decision_maker import DecisionMaker
from niches.base import MarketType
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
    cfg.priority_min_score = 0.25
    cfg.max_predictions_per_cycle = {"chess": 2}
    return cfg


def _seed(memory, market_id, following=False):
    memory.upsert_market(DiscoveredMarket(
        market_id=market_id, event_ticker="E", series_ticker="KXCHESS",
        title=market_id, niche="chess",
        metadata={"player_a": "A", "market_type": "match_winner"}))
    if following:
        memory.mark_following(market_id, "chess", "seed")


def _ritual(memory, config, pool):
    return StartupRitual(
        memory=memory, decision_maker=DecisionMaker(memory, config),
        niches={"chess": object()}, config=config,
        census_fn=lambda: {}, health_fn=lambda: {},
        pool_fn=lambda n: pool, predict_view_fn=lambda row, niche: None,
        audit_prime_fn=lambda: {})


def _followed_ids(memory):
    return {r["market_id"] for r in memory.get_followed_markets("chess")}


def test_declined_market_dropped(memory, config):
    _seed(memory, "DECL", following=True)
    pool = [ScoredMarket("DECL", 0.9, MarketType.DECLINED)]
    actions = _ritual(memory, config, pool)._step_portfolio_reassessment()
    assert "DECL" not in _followed_ids(memory)
    assert any(u["market_id"] == "DECL"
               and "declined" in u["reason"] for u in actions["unfollowed"])


def test_below_threshold_dropped(memory, config):
    _seed(memory, "LOW", following=True)
    pool = [ScoredMarket("LOW", 0.10, MarketType.HEAD_TO_HEAD)]
    actions = _ritual(memory, config, pool)._step_portfolio_reassessment()
    assert "LOW" not in _followed_ids(memory)
    assert any(u["market_id"] == "LOW" for u in actions["unfollowed"])


def test_vanished_follow_dropped(memory, config):
    _seed(memory, "GONE", following=True)
    actions = _ritual(memory, config, [])._step_portfolio_reassessment()
    assert "GONE" not in _followed_ids(memory)
    assert any(u["market_id"] == "GONE"
               and "no longer in priority pool" in u["reason"]
               for u in actions["unfollowed"])


def test_kept_market_stays(memory, config):
    _seed(memory, "KEEP", following=True)
    pool = [ScoredMarket("KEEP", 0.7, MarketType.HEAD_TO_HEAD)]
    actions = _ritual(memory, config, pool)._step_portfolio_reassessment()
    assert "KEEP" in _followed_ids(memory)
    assert any(k["market_id"] == "KEEP" for k in actions["kept"])


def test_new_candidate_promoted_respecting_max_n(memory, config):
    # One kept follow + three strong candidates; max_n=2 → only one promoted.
    _seed(memory, "KEEP", following=True)
    for mid in ("C1", "C2", "C3"):
        _seed(memory, mid)
    pool = [
        ScoredMarket("KEEP", 0.7, MarketType.HEAD_TO_HEAD),
        ScoredMarket("C1", 0.9, MarketType.HEAD_TO_HEAD),
        ScoredMarket("C2", 0.8, MarketType.HEAD_TO_HEAD),
        ScoredMarket("C3", 0.75, MarketType.HEAD_TO_HEAD),
    ]
    actions = _ritual(memory, config, pool)._step_portfolio_reassessment()
    followed = _followed_ids(memory)
    assert "KEEP" in followed
    assert len(followed) == 2                 # max_n respected
    assert len(actions["added"]) == 1
    assert actions["added"][0]["market_id"] == "C1"     # highest scorer wins


def test_rotations_recorded(memory, config):
    _seed(memory, "DROP", following=True)
    _seed(memory, "NEW")
    pool = [ScoredMarket("DROP", 0.05, MarketType.HEAD_TO_HEAD),
            ScoredMarket("NEW", 0.9, MarketType.HEAD_TO_HEAD)]
    _ritual(memory, config, pool)._step_portfolio_reassessment()
    rotations = memory.get_portfolio_rotations("chess")
    origins = {r["origin"] for r in rotations}
    assert origins == {"startup_ritual"}
