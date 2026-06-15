"""Sprint 13 Part A — the niche on/off toggle infrastructure.

Disabled niches are skipped by the scan loop; re-enabling resumes them; and a
disabled niche's already-followed markets still settle (the settlement path never
consults the toggle), preserving the track record.
"""

import pytest

from store.market_memory import MarketMemory


@pytest.fixture
def mem(tmp_path):
    m = MarketMemory(str(tmp_path / "mem.sqlite"))
    yield m
    m.close()


# ----------------------------------------------------- memory helpers + seed
def test_default_seed_cs2_disabled_others_enabled(mem):
    assert mem.get_niche_status("chess")["enabled"] is True
    assert mem.get_niche_status("mlb")["enabled"] is True
    cs2 = mem.get_niche_status("cs2")
    assert cs2["enabled"] is False
    assert "PandaScore" in cs2["disabled_reason"]


def test_unknown_niche_status_is_none(mem):
    assert mem.get_niche_status("soccer") is None


def test_set_niche_enabled_round_trip(mem):
    mem.set_niche_enabled("chess", False, reason="dormant between majors",
                          notes="re-enable for Candidates")
    st = mem.get_niche_status("chess")
    assert st["enabled"] is False
    assert st["disabled_reason"] == "dormant between majors"
    assert st["operator_notes"] == "re-enable for Candidates"
    assert st["last_disabled_at"]

    mem.set_niche_enabled("chess", True)
    st = mem.get_niche_status("chess")
    assert st["enabled"] is True
    assert st["disabled_reason"] == ""        # reason cleared on enable
    assert st["last_enabled_at"]


def test_set_niche_enabled_creates_row_for_new_niche(mem):
    mem.set_niche_enabled("soccer", True, notes="July launch")
    st = mem.get_niche_status("soccer")
    assert st["enabled"] is True
    assert st["operator_notes"] == "July launch"


def test_list_niche_statuses(mem):
    statuses = {s["niche"]: s for s in mem.list_niche_statuses()}
    assert {"chess", "cs2", "mlb"} <= set(statuses)
    assert statuses["cs2"]["enabled"] is False


# ----------------------------------------------------- orchestrator behavior
@pytest.fixture
def orch(config, tmp_path, monkeypatch):
    monkeypatch.delenv("LIVE_TRADING", raising=False)
    from core.orchestrator import Orchestrator
    config.memory_path = str(tmp_path / "o_mem.sqlite")
    config.ledger_path = str(tmp_path / "o_led.sqlite")
    config.kill_switch_file = str(tmp_path / ".k")
    config.ai_enabled = False
    config.discord_enabled = False
    return Orchestrator(config)


def test_disabled_niche_skipped_in_scan(orch, monkeypatch):
    scanned = []
    monkeypatch.setattr(orch, "_discovery_pass", lambda: {})
    monkeypatch.setattr(orch, "scan_niche", lambda name: scanned.append(name))
    orch.scan_all()
    # cs2 ships disabled (default seed) → skipped; chess + mlb scanned.
    assert "cs2" not in scanned
    assert "chess" in scanned and "mlb" in scanned


def test_reenabling_resumes_scanning(orch, monkeypatch):
    scanned = []
    monkeypatch.setattr(orch, "_discovery_pass", lambda: {})
    monkeypatch.setattr(orch, "scan_niche", lambda name: scanned.append(name))
    orch.memory.set_niche_enabled("cs2", True)
    orch._disabled_niches.discard("cs2")
    orch.scan_all()
    assert "cs2" in scanned


def test_disabling_persists_and_is_honored_after(orch, monkeypatch):
    scanned = []
    monkeypatch.setattr(orch, "_discovery_pass", lambda: {})
    monkeypatch.setattr(orch, "scan_niche", lambda name: scanned.append(name))
    orch.memory.set_niche_enabled("mlb", False, reason="offseason")
    orch._disabled_niches.add("mlb")
    orch.scan_all()
    assert "mlb" not in scanned


def test_disabled_niche_markets_still_settle(orch):
    """A disabled niche's followed markets still resolve — the settlement path
    never consults the toggle, so the track record is preserved."""
    from discovery.market_discovery import DiscoveredMarket
    dm = DiscoveredMarket(
        market_id="KXMLBGAME-26JUN15LADNYM-LAD", event_ticker="E",
        series_ticker="KXMLBGAME", title="Dodgers vs Mets", niche="mlb",
        closes_at="2026-06-15T22:00:00Z",
        metadata={"market_type": "match_winner", "subject_team": "LAD"})
    orch.memory.upsert_market(dm)
    orch.memory.mark_following(dm.market_id, "mlb", "followed before disable")
    # Disable mlb AFTER following a market.
    orch.memory.set_niche_enabled("mlb", False, reason="offseason")
    orch._disabled_niches.add("mlb")
    # Settlement still flows through memory unaffected by the toggle.
    orch.memory.settle_market(dm.market_id, outcome_yes=True)
    row = orch.memory.get_market(dm.market_id)
    assert row["settled"] == 1
    assert row["outcome_yes"] == 1
