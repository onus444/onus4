"""Sprint 7 §6: re-evaluation on capability availability. When a capability the
bot builds itself comes online, the markets waiting on it get re-predicted and a
system embed announces it."""

import os
import tempfile

import pytest

from discovery.market_discovery import DiscoveredMarket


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


def _followed_market(orch):
    dm = DiscoveredMarket(
        market_id="KXCHESSTT-1", event_ticker="E", series_ticker="KXCHESSTT",
        title="Will Carlsen win Titled Tuesday?", niche="chess",
        metadata={"player_a": "Carlsen", "tournament": "Titled Tuesday",
                  "market_type": "tournament_winner"})
    orch.memory.upsert_market(dm)
    orch.memory.mark_following("KXCHESSTT-1", "chess", "predicted")


def test_mark_capability_added_repredicts_followed(orch, monkeypatch):
    _followed_market(orch)
    calls = []
    monkeypatch.setattr(orch, "_repredict_followed",
                        lambda niche: calls.append(niche))
    announced = []
    monkeypatch.setattr(orch.reporter, "capability_online",
                        lambda niche, cap, n: announced.append((niche, cap, n)))

    orch.mark_capability_added("chess_player_resolver", "chess")

    assert calls == ["chess"]                       # followed markets re-predicted
    assert orch.memory.has_capability("chess_player_resolver", "chess")
    assert announced and announced[0][0] == "chess"
    assert announced[0][2] >= 1                      # ≥1 market re-evaluated


def test_pending_capability_is_tracked_and_resolved(orch, monkeypatch):
    monkeypatch.setattr(orch, "_repredict_followed", lambda niche: None)
    monkeypatch.setattr(orch.reporter, "capability_online",
                        lambda *a, **k: None)
    orch.mark_capability_pending("fide_crosswalk", "chess", "KXCHESSTT-9")
    assert orch.memory.get_pending_capability_markets("fide_crosswalk",
                                                      "chess") == ["KXCHESSTT-9"]
    orch.mark_capability_added("fide_crosswalk", "chess")
    # Coming online resolves the pending request so it isn't re-run forever.
    assert orch.memory.get_pending_capability_markets("fide_crosswalk",
                                                      "chess") == []


def test_bootstrap_is_idempotent_via_capability_ledger(orch, monkeypatch):
    # If the capability is already marked, _bootstrap_chess does no work.
    orch.memory.mark_capability_added("chess_player_resolver", "chess")
    orch.memory.mark_capability_added("chess_titled_tuesday", "chess")
    boot = []
    monkeypatch.setattr(orch.niches["chess"], "bootstrap_player_handles",
                        lambda *a, **k: boot.append("handles") or 0)
    monkeypatch.setattr(orch.niches["chess"], "backfill_titled_tuesday",
                        lambda *a, **k: boot.append("tt") or 0)
    orch._bootstrap_chess()
    assert boot == []                               # nothing re-bootstrapped
