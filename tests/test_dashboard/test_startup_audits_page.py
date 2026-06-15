"""Sprint 11 Part B: the /startup-audits list + detail pages render, with
capability deltas highlighted and the five-step record shown."""

import pytest
from starlette.testclient import TestClient

from core.startup_ritual import StartupAuditRecord
from dashboard.app import create_app
from dashboard.config import DashboardConfig
from store.market_memory import MarketMemory


@pytest.fixture
def audited_client(tmp_path):
    mem_path = str(tmp_path / "mem.sqlite")
    mem = MarketMemory(mem_path)
    record = StartupAuditRecord(
        started_at="2026-06-15T06:00:00Z", completed_at="2026-06-15T06:00:12Z",
        duration_seconds=12.3,
        step_1_capabilities={
            "summary": "2 niches, 3 models, 5 data sources",
            "deltas_added": ["data_sources: pandascore"],
            "deltas_removed": ["data_sources: lichess"],
            "current": {"mode": "PAPER",
                        "anthropic_credits_available": {"status": "ok"}}},
        step_2_data_sources={"chesscom": {"status": "healthy",
                                          "latency_ms": 42.0}},
        step_3_portfolio={
            "kept": [{"market_id": "K1"}],
            "unfollowed": [{"market_id": "U1", "reason": "score 0.10 below "
                            "threshold"}],
            "added": [{"market_id": "A1", "score": 0.61}]},
        step_4_decisions={
            "decisions_made": [{"market_id": "K1", "direction": "YES",
                                "probability": 0.62}],
            "decisions_skipped": []},
        step_5_audit_prime={"status": "queued"},
        process_pid=4321)
    mem.save_startup_audit(record)
    mem.close()
    cfg = DashboardConfig(memory_path=mem_path,
                          ledger_path=str(tmp_path / "led.sqlite"))
    return TestClient(create_app(cfg))


def test_list_page_renders(audited_client):
    r = audited_client.get("/startup-audits")
    assert r.status_code == 200
    assert "Startup audits" in r.text
    assert "PAPER" in r.text


def test_detail_page_shows_five_steps(audited_client):
    r = audited_client.get("/startup-audits/1")
    assert r.status_code == 200
    assert "Capability census" in r.text
    assert "Data source health" in r.text
    assert "Portfolio reassessment" in r.text
    assert "Definitive decisions" in r.text
    assert "Auditor priming" in r.text


def test_detail_highlights_capability_deltas(audited_client):
    r = audited_client.get("/startup-audits/1")
    assert "pandascore" in r.text          # gained
    assert "lichess" in r.text             # lost


def test_detail_shows_portfolio_and_decisions(audited_client):
    r = audited_client.get("/startup-audits/1")
    assert "U1" in r.text                  # dropped market
    assert "A1" in r.text                  # added market
    assert "K1" in r.text                  # decision market
    assert "chesscom" in r.text            # data-source health


def test_nav_link_present(audited_client):
    r = audited_client.get("/startup-audits")
    assert 'href="/startup-audits"' in r.text


def test_empty_state_for_fresh_db(tmp_path):
    mem_path = str(tmp_path / "empty.sqlite")
    MarketMemory(mem_path).close()
    cfg = DashboardConfig(memory_path=mem_path,
                          ledger_path=str(tmp_path / "led.sqlite"))
    client = TestClient(create_app(cfg))
    r = client.get("/startup-audits")
    assert r.status_code == 200
    assert "No startup rituals recorded yet" in r.text


def test_missing_audit_detail(audited_client):
    r = audited_client.get("/startup-audits/999")
    assert r.status_code == 200
    assert "not found" in r.text.lower()
