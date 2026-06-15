"""Sprint 11 Part C: mid-session portfolio rotation. The displacement margin is
enforced; protected follows (recent unresolved decision, soon-closing) are never
displaced; the per-cycle max is respected."""

import time

import pytest

from config.global_config import GlobalConfig
from discovery.market_discovery import DiscoveredMarket
from discovery.market_prioritizer import PortfolioRotation, ScoredMarket
from store.market_memory import MarketMemory


def _iso_in(hours):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ",
                         time.gmtime(time.time() + hours * 3600.0))


@pytest.fixture
def memory(tmp_path):
    mem = MarketMemory(str(tmp_path / "mem.sqlite"))
    yield mem
    mem.close()


@pytest.fixture
def config():
    cfg = GlobalConfig()
    cfg.rotation_displacement_margin = 0.10
    cfg.rotation_protected_decision_hours = 24
    cfg.rotation_protected_closing_hours = 24
    cfg.rotation_per_cycle_max = 2
    return cfg


def _follow(memory, market_id, score, closes_in_hours=240):
    memory.upsert_market(DiscoveredMarket(
        market_id=market_id, event_ticker="E", series_ticker="KXCHESS",
        title=market_id, niche="chess", closes_at=_iso_in(closes_in_hours),
        metadata={"player_a": "A", "market_type": "match_winner"}))
    memory.mark_following(market_id, "chess", "seed")
    memory.record_priority(market_id, "chess", score, 1, "seed", predicted=True)


def _candidate(memory, market_id, score):
    """A discovered-but-unfollowed candidate (must exist for mark_following)."""
    memory.upsert_market(DiscoveredMarket(
        market_id=market_id, event_ticker="E", series_ticker="KXCHESS",
        title=market_id, niche="chess", closes_at=_iso_in(240),
        metadata={"player_a": "B", "market_type": "match_winner"}))
    return ScoredMarket(market_id, score, None, _iso_in(240))


def test_displacement_when_margin_met(memory, config):
    _follow(memory, "LOW", 0.30)
    rot = PortfolioRotation(memory, config)
    rot.start_cycle()
    result = rot.consider_displacement("chess", _candidate(memory, "NEW", 0.45))
    assert result is not None
    followed = {r["market_id"] for r in memory.get_followed_markets("chess")}
    assert followed == {"NEW"}


def test_no_displacement_below_margin(memory, config):
    _follow(memory, "LOW", 0.40)
    rot = PortfolioRotation(memory, config)
    rot.start_cycle()
    # 0.45 - 0.40 = 0.05 < 0.10 margin → no displacement.
    assert rot.consider_displacement("chess", _candidate(memory, "NEW", 0.45)) is None
    followed = {r["market_id"] for r in memory.get_followed_markets("chess")}
    assert followed == {"LOW"}


def test_recent_unresolved_decision_is_protected(memory, config):
    _follow(memory, "COMMITTED", 0.20)
    # A standing decision committed just now → protected for 24h.
    memory.record_decision(market_id="COMMITTED", niche="chess",
                           direction="YES", probability=0.6, confidence=0.4)
    rot = PortfolioRotation(memory, config)
    rot.start_cycle()
    assert rot.consider_displacement("chess", _candidate(memory, "NEW", 0.95)) is None
    followed = {r["market_id"] for r in memory.get_followed_markets("chess")}
    assert "COMMITTED" in followed


def test_soon_closing_market_is_protected(memory, config):
    _follow(memory, "CLOSING", 0.20, closes_in_hours=5)   # < 24h
    rot = PortfolioRotation(memory, config)
    rot.start_cycle()
    assert rot.consider_displacement("chess", _candidate(memory, "NEW", 0.95)) is None
    followed = {r["market_id"] for r in memory.get_followed_markets("chess")}
    assert "CLOSING" in followed


def test_per_cycle_max_respected(memory, config):
    config.rotation_per_cycle_max = 1
    _follow(memory, "L1", 0.20)
    _follow(memory, "L2", 0.21)
    rot = PortfolioRotation(memory, config)
    rot.start_cycle()
    assert rot.consider_displacement("chess", _candidate(memory, "N1", 0.95)) is not None
    # Second displacement this cycle is refused by the per-cycle cap.
    assert rot.consider_displacement("chess", _candidate(memory, "N2", 0.95)) is None
    # start_cycle resets the budget.
    rot.start_cycle()
    assert rot.consider_displacement("chess", _candidate(memory, "N2", 0.95)) is not None


def test_rotation_persisted(memory, config):
    _follow(memory, "LOW", 0.20)
    rot = PortfolioRotation(memory, config)
    rot.start_cycle()
    rot.consider_displacement("chess", _candidate(memory, "NEW", 0.95))
    rows = memory.get_portfolio_rotations("chess")
    assert len(rows) == 1
    assert rows[0]["origin"] == "mid_session"
    assert rows[0]["dropped_market_id"] == "LOW"
    assert rows[0]["added_market_id"] == "NEW"
