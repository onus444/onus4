"""Sprint 10 §A: the /track-record page renders the per-model summary, the
rolling-Brier sparkline data, and expandable best/worst calls."""


def test_track_record_page_renders(client):
    r = client.get("/track-record")
    assert r.status_code == 200
    assert "Track Record" in r.text
    # The resolved decision's model appears.
    assert "chess_tournament_winner_v2" in r.text


def test_track_record_shows_win_rate_and_brier(client):
    r = client.get("/track-record")
    assert "Win rate" in r.text
    assert "Avg Brier" in r.text
    # The seeded resolved decision (YES @ 0.62, outcome YES) is a correct call.
    assert "Top calls" in r.text


def test_track_record_has_sparkline_hook(client):
    r = client.get("/track-record")
    # The rolling-Brier sparkline container the page JS binds to.
    assert "brier-sparkline" in r.text


def test_track_record_nav_link_present(client):
    r = client.get("/track-record")
    assert 'href="/track-record"' in r.text


def test_track_record_empty_state_for_fresh_db(tmp_path):
    """A database with no resolved decisions shows the populates-on-settlement
    empty state rather than erroring."""
    from starlette.testclient import TestClient

    from dashboard.app import create_app
    from dashboard.config import DashboardConfig
    from store.market_memory import MarketMemory

    mem_path = str(tmp_path / "empty_memory.sqlite")
    MarketMemory(mem_path).close()              # migrations only, no decisions
    cfg = DashboardConfig(memory_path=mem_path,
                          ledger_path=str(tmp_path / "empty_ledger.sqlite"))
    client = TestClient(create_app(cfg))
    r = client.get("/track-record")
    assert r.status_code == 200
    assert "No resolved decisions yet" in r.text
