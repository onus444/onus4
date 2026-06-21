"""Prediction detail renders all panels; missing data shows empty states."""


def test_detail_renders_all_panels(client):
    r = client.get("/predictions/KXC-1")
    assert r.status_code == 200
    assert "Carlsen wins Titled Tuesday" in r.text   # header
    assert "Probability over time" in r.text         # chart panel
    assert "Fee &amp; edge" in r.text or "Fee" in r.text
    assert "AI reasoning history" in r.text
    assert "Carlsen underpriced" in r.text           # the seeded AI rationale
    assert "Confidence" in r.text


def test_detail_subject_context(client):
    r = client.get("/predictions/KXC-1")
    assert "Subject context" in r.text
    assert "MagnusCarlsen" in r.text                 # cached handle surfaced


def test_settled_market_shows_settlement(client):
    r = client.get("/predictions/KXC-2")
    assert r.status_code == 200
    assert "Settlement" in r.text
    assert "SETTLED" in r.text


def test_missing_market_empty_state(client):
    r = client.get("/predictions/GHOST-1")
    assert r.status_code == 200
    assert "Market not found" in r.text


def test_detail_has_kalshi_link(client):
    r = client.get("/predictions/KXC-1")
    assert r.status_code == 200
    # KXC-1 is seeded with series KXCHESS / event E1 → lowercased Kalshi URL.
    assert "Open on Kalshi" in r.text
    assert "https://kalshi.com/markets/kxchess/e1" in r.text


def test_detail_no_series_ticker_omits_link_without_error(tmp_path):
    """A market with no series ticker renders fine — the link is just absent."""
    from starlette.testclient import TestClient

    from dashboard.app import create_app
    from dashboard.config import DashboardConfig
    from discovery.market_discovery import DiscoveredMarket
    from store.ledger import Ledger
    from store.market_memory import MarketMemory

    mem_path = str(tmp_path / "memory.sqlite")
    led_path = str(tmp_path / "ledger.sqlite")
    Ledger(led_path).close()
    m = MarketMemory(mem_path)
    # A single-token id has no dash to split into series/event, so no confident
    # Kalshi URL can be built and the link is omitted (real Kalshi tickers always
    # carry a SERIES-EVENT-... shape, from which the link module derives a link).
    dm = DiscoveredMarket(
        market_id="NOSERIES", event_ticker="", series_ticker="",
        title="No-ticker market", niche="chess",
        closes_at="2026-06-20T22:00:00Z", yes_bid=0.48, yes_ask=0.52,
        volume=100, metadata={"player_a": "Anon",
                              "market_type": "tournament_winner"})
    m.upsert_market(dm)
    m.record_prediction("NOSERIES", "chess", {
        "model_prob": 0.5, "ai_adjusted_prob": 0.5, "implied_prob": 0.5,
        "net_edge": -0.01, "decision": "PASS", "pass_reason": "no edge"})
    m.close()

    client = TestClient(create_app(DashboardConfig(memory_path=mem_path,
                                                   ledger_path=led_path)))
    r = client.get("/predictions/NOSERIES")
    assert r.status_code == 200
    assert "No-ticker market" in r.text          # page rendered fine
    assert "Open on Kalshi" not in r.text         # link absent, no crash
