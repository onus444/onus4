"""Pause / resume (Sprint 5 section 4).

Followed markets and pending data requests persist across a restart, and on
startup a pending request whose data source has become available triggers
re-prediction of the followed markets that asked for it.
"""

import os
import tempfile

import pytest

from discovery.market_discovery import DiscoveredMarket
from store.market_memory import MarketMemory


def _dm(market_id, niche="cs2"):
    return DiscoveredMarket(
        market_id=market_id, event_ticker="E", series_ticker="KXCS2",
        title="NaVi vs G2", niche=niche, closes_at="2026-06-20T22:00:00Z",
        yes_bid=0.48, yes_ask=0.52, volume=5000,
        metadata={"team_a": "NaVi", "team_b": "G2", "game": "CS2"})


# ----------------------------------------------------- persistence
def test_followed_markets_persist_across_restart():
    d = tempfile.mkdtemp()
    path = os.path.join(d, "mem.sqlite")
    mem = MarketMemory(path)
    mem.upsert_market(_dm("KXCS2-1"))
    mem.upsert_market(_dm("KXCS2-2"))
    mem.mark_following("KXCS2-1", "cs2", "predicted this cycle")
    mem.close()

    # "Restart": reopen the same DB file.
    mem2 = MarketMemory(path)
    followed = {m["market_id"] for m in mem2.get_followed_markets("cs2")}
    assert followed == {"KXCS2-1"}
    mem2.close()


def test_pending_data_request_persists_and_dedups():
    d = tempfile.mkdtemp()
    path = os.path.join(d, "mem.sqlite")
    mem = MarketMemory(path)
    mem.record_pending_data_request("KXCS2-1", "pandascore",
                                    "live CS2 results", niche="cs2")
    mem.record_pending_data_request("KXCS2-1", "pandascore",
                                    "live CS2 results", niche="cs2")  # dup
    mem.close()

    mem2 = MarketMemory(path)
    pending = mem2.get_pending_data_requests()
    assert len(pending) == 1                        # de-duplicated
    assert pending[0]["data_source"] == "pandascore"
    mem2.close()


def test_fulfilling_request_returns_rows_and_clears_pending():
    mem = MarketMemory(":memory:")
    mem.record_pending_data_request("KXCS2-1", "pandascore", "x", niche="cs2")
    mem.record_pending_data_request("KXCS2-2", "pandascore", "y", niche="cs2")
    rows = mem.mark_data_request_fulfilled("pandascore")
    assert {r["market_id"] for r in rows} == {"KXCS2-1", "KXCS2-2"}
    assert mem.get_pending_data_requests() == []    # nothing pending now
    mem.close()


def test_settle_unfollows_market():
    mem = MarketMemory(":memory:")
    mem.upsert_market(_dm("KXCS2-1"))
    mem.mark_following("KXCS2-1", "cs2", "predicted")
    assert mem.get_followed_markets("cs2")
    mem.settle_market("KXCS2-1", outcome_yes=True)
    assert mem.get_followed_markets("cs2") == []
    mem.close()


# ------------------------------------------- orchestrator startup recheck
@pytest.fixture
def orch(config):
    from core.orchestrator import Orchestrator
    d = tempfile.mkdtemp()
    config.ledger_path = os.path.join(d, "l.sqlite")
    config.memory_path = os.path.join(d, "m.sqlite")
    config.kill_switch_file = os.path.join(d, ".k")
    config.ai_enabled = False
    config.discord_enabled = False
    return Orchestrator(config)


def test_recheck_repredicts_when_source_available(orch, monkeypatch):
    orch.memory.upsert_market(_dm("KXCS2-1"))
    orch.memory.mark_following("KXCS2-1", "cs2", "predicted")
    orch.memory.record_pending_data_request("KXCS2-1", "pandascore",
                                             "live CS2 results", niche="cs2")

    # The source has since become available.
    monkeypatch.setattr(orch, "_data_source_available",
                        lambda name: name == "pandascore")
    repredicted = []
    monkeypatch.setattr(orch, "_repredict_followed",
                        lambda niche: repredicted.append(niche))

    orch._recheck_pending_data()

    assert repredicted == ["cs2"]                 # re-ran the followed niche
    assert orch.memory.get_pending_data_requests() == []   # request fulfilled


def test_recheck_noop_when_source_unavailable(orch, monkeypatch):
    orch.memory.record_pending_data_request("KXCS2-1", "pandascore", "x",
                                             niche="cs2")
    monkeypatch.setattr(orch, "_data_source_available", lambda name: False)
    repredicted = []
    monkeypatch.setattr(orch, "_repredict_followed",
                        lambda niche: repredicted.append(niche))

    orch._recheck_pending_data()

    assert repredicted == []                           # nothing re-run
    assert len(orch.memory.get_pending_data_requests()) == 1   # still pending
