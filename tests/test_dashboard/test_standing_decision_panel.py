"""Sprint 11 Part B: the STANDING DECISION panel on the prediction-detail page.
Renders for unresolved (awaiting) and resolved (verdict) decisions; origin
badges are correct."""

import pytest
from starlette.testclient import TestClient

from dashboard.app import create_app
from dashboard.config import DashboardConfig
from discovery.market_discovery import DiscoveredMarket
from store.market_memory import MarketMemory


def test_unresolved_decision_shows_awaiting(client):
    # KXC-1 carries an unresolved committed decision (see conftest seed).
    r = client.get("/predictions/KXC-1")
    assert r.status_code == 200
    assert "Standing decision" in r.text
    assert "awaiting market resolution" in r.text
    # Scheduled origin → the 6h-refresh badge.
    assert "6h-refresh" in r.text


def test_resolved_decision_shows_verdict(client):
    # KXC-2's decision was resolved YES (a correct YES @ 0.62 call).
    r = client.get("/predictions/KXC-2")
    assert r.status_code == 200
    assert "Standing decision" in r.text
    assert "Resolved" in r.text
    assert "correct" in r.text
    assert "Brier contribution" in r.text


def test_no_decision_no_panel(client):
    # A market with no committed decision shows no standing-decision panel.
    r = client.get("/predictions/KXC-S0")
    assert r.status_code == 200
    assert "Standing decision" not in r.text


@pytest.fixture
def startup_client(tmp_path):
    mem_path = str(tmp_path / "mem.sqlite")
    mem = MarketMemory(mem_path)
    mem.upsert_market(DiscoveredMarket(
        market_id="KXS-1", event_ticker="E", series_ticker="KXCHESS",
        title="Startup market", niche="chess",
        metadata={"player_a": "A", "market_type": "match_winner"}))
    mem.mark_following("KXS-1", "chess", "seed")
    mem.record_decision(market_id="KXS-1", niche="chess", direction="YES",
                        probability=0.66, confidence=0.4,
                        ai_reasoning="committed at boot", origin="startup_ritual")
    mem.close()
    cfg = DashboardConfig(memory_path=mem_path,
                          ledger_path=str(tmp_path / "led.sqlite"))
    return TestClient(create_app(cfg))


def test_startup_origin_badge(startup_client):
    r = startup_client.get("/predictions/KXS-1")
    assert r.status_code == 200
    assert "Standing decision" in r.text
    assert "startup" in r.text
    assert "committed at boot" in r.text


def test_followed_tab_shows_standing_decision_column(startup_client):
    r = startup_client.get("/niche/chess")
    assert r.status_code == 200
    assert "Standing" in r.text          # the new column header
    # The standing call (YES) renders in the followed row.
    assert "KXS-1" in r.text
