"""The /mlb/live page renders the board the niche published to system_state:
games grouped with their identified props, and an empty state when none."""

from fastapi.testclient import TestClient

from dashboard.app import create_app
from dashboard.config import DashboardConfig
from store.market_memory import MarketMemory


def _client(tmp_path, board=None):
    mem_path = str(tmp_path / "memory.sqlite")
    mem = MarketMemory(mem_path)
    try:
        if board is not None:
            mem.system.set_system_state("mlb_live_board", board)
    finally:
        mem.close()
    cfg = DashboardConfig(memory_path=mem_path,
                          ledger_path=str(tmp_path / "ledger.sqlite"))
    return TestClient(create_app(cfg))


def test_live_page_empty_when_no_board(tmp_path):
    client = _client(tmp_path, board=None)
    r = client.get("/mlb/live")
    assert r.status_code == 200
    assert "No games on the board yet" in r.text


def test_live_page_renders_games_and_props(tmp_path):
    board = {
        "as_of": 1_000_000.0,
        "games": [{
            "game_pk": 1, "home_team": "Pirates", "away_team": "Cubs",
            "venue": "PNC Park", "game_datetime": "2026-06-20T23:05:00Z",
            "state": "live",
            "intel": ["Game state: LIVE", "1 followed prop(s) · 1 actionable recommendation(s)"],
            "actionable_props": [{
                "market_id": "KXMLBSO-1", "player": "Paul Skenes",
                "market_type": "player_strikeouts",
                "label": "Pitcher Strikeouts O/U", "line": 6.5,
                "direction": "YES", "model_prob": 0.63, "confidence": 0.7,
                "actionable": True,
                "opportunity": "Paul Skenes · Pitcher Strikeouts O/U · line 6.5 · → YES · (63% model)",
                "summary": "High-K arm vs whiff-prone lineup",
                "key_points": ["K/9 supports the over", "Normal workload expected"],
            }],
            "props": [{
                "market_id": "KXMLBSO-1", "player": "Paul Skenes",
                "market_type": "player_strikeouts",
                "label": "Pitcher Strikeouts O/U", "line": 6.5,
                "direction": "YES", "model_prob": 0.63, "confidence": 0.7,
            }],
        }],
        "unmatched_props": [],
    }
    client = _client(tmp_path, board=board)

    r = client.get("/mlb/live")
    assert r.status_code == 200
    assert "Cubs" in r.text and "Pirates" in r.text
    assert "Paul Skenes" in r.text
    assert "LIVE" in r.text
    assert "Actionable prop bets" in r.text
    assert "What we know about this game" in r.text

    # The HTMX-polled fragment renders the same board body on its own.
    frag = client.get("/mlb/live/board")
    assert frag.status_code == 200
    assert "Paul Skenes" in frag.text
