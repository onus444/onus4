"""Sprint 11 Part E: the auditor's new niche-agnostic heuristics — H7 (startup
portfolio churn) and H8 (stale standing decisions). Both fire on synthetic data
driven entirely by the tables, never by niche names."""

import time

import pytest

from audit.sampler import _h7_startup_portfolio_churn, _h8_stale_decisions
from discovery.market_discovery import DiscoveredMarket
from store.market_memory import MarketMemory


class _StartupRec:
    """A duck-typed StartupAuditRecord for save_startup_audit."""
    def __init__(self, portfolio):
        self.started_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        self.completed_at = self.started_at
        self.duration_seconds = 1.0
        self.step_1_capabilities = {}
        self.step_2_data_sources = {}
        self.step_3_portfolio = portfolio
        self.step_4_decisions = {}
        self.step_5_audit_prime = {}
        self.process_pid = 1
        self.notes = ""


@pytest.fixture
def memory(tmp_path):
    mem = MarketMemory(str(tmp_path / "mem.sqlite"))
    yield mem
    mem.close()


def test_h7_fires_on_high_churn(memory):
    # Two rituals each rotating most of the portfolio (5 rotated of 6 total).
    for _ in range(2):
        memory.save_startup_audit(_StartupRec({
            "kept": [{"market_id": "K"}],
            "unfollowed": [{"market_id": f"U{i}"} for i in range(3)],
            "added": [{"market_id": f"A{i}"} for i in range(2)],
        }))
    findings = _h7_startup_portfolio_churn(memory)
    assert len(findings) == 1
    assert findings[0].category == "architecture"
    assert "rotate" in findings[0].title.lower()


def test_h7_quiet_on_stable_portfolio(memory):
    for _ in range(3):
        memory.save_startup_audit(_StartupRec({
            "kept": [{"market_id": f"K{i}"} for i in range(8)],
            "unfollowed": [],
            "added": [{"market_id": "A"}],
        }))
    assert _h7_startup_portfolio_churn(memory) == []


def test_h7_needs_min_audits(memory):
    memory.save_startup_audit(_StartupRec({
        "kept": [], "unfollowed": [{"market_id": "U"}],
        "added": [{"market_id": "A"}]}))
    assert _h7_startup_portfolio_churn(memory) == []   # only one audit


def _stale_follow(memory, market_id, days_ago):
    memory.upsert_market(DiscoveredMarket(
        market_id=market_id, event_ticker="E", series_ticker="KXCHESS",
        title=market_id, niche="chess",
        metadata={"player_a": "A", "market_type": "match_winner"}))
    memory.mark_following(market_id, "chess", "seed")
    decision_id = memory.record_decision(
        market_id=market_id, niche="chess", direction="YES", probability=0.6,
        confidence=0.4)
    stale = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                          time.gmtime(time.time() - days_ago * 86400.0))
    with memory._lock:
        memory._conn.execute(
            "UPDATE market_decisions SET decided_at=? WHERE decision_id=?",
            (stale, decision_id))
        memory._conn.commit()


def test_h8_fires_on_stale_decisions(memory):
    for i in range(6):                       # > 5 stale follows
        _stale_follow(memory, f"S{i}", days_ago=10)
    findings = _h8_stale_decisions(memory)
    chess = [f for f in findings if f.affected_niche == "chess"]
    assert len(chess) == 1
    assert chess[0].category == "config"
    assert "stale" in chess[0].title.lower()


def test_h8_quiet_when_decisions_fresh(memory):
    for i in range(6):
        _stale_follow(memory, f"F{i}", days_ago=1)   # well within 7 days
    findings = [f for f in _h8_stale_decisions(memory)
                if f.affected_niche == "chess"]
    assert findings == []


def test_h8_ignores_resolved_decisions(memory):
    for i in range(6):
        _stale_follow(memory, f"R{i}", days_ago=10)
        memory.resolve_decisions(f"R{i}", outcome_yes=True)
    findings = [f for f in _h8_stale_decisions(memory)
                if f.affected_niche == "chess"]
    assert findings == []
