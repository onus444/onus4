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
    # Followed Kalshi props are now a collapsed secondary; theses lead.
    assert "Kalshi markets for this game" in r.text
    assert "Standing recommendations" in r.text
    assert "What we know about this game" in r.text

    # The HTMX-polled fragment renders the same board body on its own.
    frag = client.get("/mlb/live/board")
    assert frag.status_code == 200
    assert "Paul Skenes" in frag.text


def test_live_page_renders_early_read(tmp_path):
    mem_path = str(tmp_path / "memory.sqlite")
    mem = MarketMemory(mem_path)
    try:
        mem.system.set_system_state("mlb_live_board", {
            "as_of": 1_000_000.0, "unmatched_props": [],
            "games": [{
                "game_pk": 7, "home_team": "Red Sox", "away_team": "Yankees",
                "state": "scheduled", "game_datetime": "2026-06-21T23:05:00Z",
                "preview": {
                    "away_team": "Yankees", "home_team": "Red Sox",
                    "away_starter": {"name": "Gerrit Cole", "k9": 11.0,
                                     "hr9": 0.9, "era": 2.8},
                    "home_starter": {"name": "Brayan Bello", "era": 4.0},
                    "away_form": {"win_pct": 0.58, "ops": 0.76},
                    "home_form": {}, "park_factor": None},
            }],
        })
    finally:
        mem.close()
    cfg = DashboardConfig(memory_path=mem_path,
                          ledger_path=str(tmp_path / "ledger.sqlite"))
    r = TestClient(create_app(cfg)).get("/mlb/live")
    assert r.status_code == 200
    assert "Early read" in r.text
    assert "Gerrit Cole" in r.text and "11.0 K/9" in r.text


def test_live_page_renders_theses_and_winrates(tmp_path):
    mem_path = str(tmp_path / "memory.sqlite")
    mem = MarketMemory(mem_path)
    try:
        mem.system.set_system_state("mlb_live_board", {
            "as_of": 1_000_000.0, "unmatched_props": [],
            "games": [{
                "game_pk": 1, "home_team": "Pirates", "away_team": "Cubs",
                "state": "pregame", "game_datetime": "2026-06-20T23:05:00Z",
                "theses": [{
                    "headline": "FADE — Punchless Pete is very unlikely to homer",
                    "player": "Punchless Pete", "side": "NO",
                    "expected_display": "0.2 HR", "expected_stat": "HR",
                    "line": 1, "threshold_mode": "at_least", "model_prob": 0.03,
                    "confidence_pct": 40, "strength": "strong",
                    "summary_line": "model 3% vs typical 11% (edge -8%)",
                    "reasons": ["Pete: 0.2% HR/PA"], "market_type": "player_home_run",
                    "kalshi_url": "http://k/hr", "kalshi_same_line": True},
                ],
            }],
        })
        mem.system.set_system_state("mlb_thesis_winrates", [
            {"market_type": "player_home_run", "side": "NO", "games": 12,
             "wins": 8, "win_rate": 8 / 12}])
    finally:
        mem.close()
    cfg = DashboardConfig(memory_path=mem_path,
                          ledger_path=str(tmp_path / "ledger.sqlite"))
    r = TestClient(create_app(cfg)).get("/mlb/live")
    assert r.status_code == 200
    assert "Today's angles" in r.text
    # The fade lands in the FADE column as a compact card (player + line), and
    # being the only/strongest fade it gets the ⭐ marker.
    assert "▼ FADE" in r.text and "▲ BACK" in r.text
    assert "Punchless Pete" in r.text
    assert "⭐" in r.text
    assert "Bet NO ↗" in r.text
    # The "which angles win" panel shows the settled win-rate (67%).
    assert "Which angles actually win" in r.text
    assert "67%" in r.text


def test_board_shows_roi_calibration_and_team_chip(tmp_path):
    mem_path = str(tmp_path / "memory.sqlite")
    mem = MarketMemory(mem_path)
    try:
        mem.system.set_system_state("mlb_live_board", {
            "as_of": 1_000_000.0, "unmatched_props": [],
            "games": [{
                "game_pk": 1, "home_team": "Astros", "away_team": "Blue Jays",
                "state": "pregame", "game_datetime": "2026-06-25T23:05:00Z",
                "theses": [{
                    "player": "George Springer", "player_team": "TOR",
                    "side": "YES", "line": 1, "threshold_mode": "at_least",
                    "expected_display": "0.4 HR", "expected_stat": "HR",
                    "model_prob": 0.18, "confidence_pct": 60, "strength": "lean",
                    "batting_order_display": "bats 2nd",
                    "market_type": "player_home_run"}],
            }],
        })
        # A 16%-win home-run BACK that's +22% ROI — the panel must show it green.
        mem.system.set_system_state("mlb_thesis_roi", [
            {"market_type": "player_home_run", "side": "YES", "bets": 50,
             "wins": 8, "recommended": 50, "win_rate": 0.16, "roi": 0.22}])
        mem.system.set_system_state("mlb_thesis_calibration", [
            {"market_type": "player_home_run", "games": 50, "predicted": 0.18,
             "actual": 0.16, "gap": 0.02}])
    finally:
        mem.close()
    cfg = DashboardConfig(memory_path=mem_path,
                          ledger_path=str(tmp_path / "ledger.sqlite"))
    html = TestClient(create_app(cfg)).get("/mlb/live").text
    assert "Which angles actually profit" in html
    assert "+22%" in html                         # the longshot reads as profit
    assert "Model calibration" in html
    # The team chip is on the angle card so cross-team props are obvious.
    assert "TOR" in html and "George Springer" in html
    # And the batting-order slot rides alongside.
    assert "bats 2nd" in html


def test_angles_split_into_back_and_fade_columns(tmp_path):
    mem_path = str(tmp_path / "memory.sqlite")
    mem = MarketMemory(mem_path)
    try:
        mem.system.set_system_state("mlb_live_board", {
            "as_of": 1_000_000.0, "unmatched_props": [],
            "games": [{
                "game_pk": 1, "home_team": "Pirates", "away_team": "Cubs",
                "state": "pregame", "game_datetime": "2026-06-20T23:05:00Z",
                "theses": [
                    {"player": "Slugger Sam", "side": "YES", "line": 2,
                     "threshold_mode": "at_least", "expected_display": "2.1 total bases",
                     "expected_stat": "total bases", "model_prob": 0.61,
                     "confidence_pct": 64, "strength": "strong",
                     "market_type": "player_total_bases"},
                    {"player": "Cold Carl", "side": "NO", "line": 1,
                     "threshold_mode": "at_least", "expected_display": "0.3 HR",
                     "expected_stat": "HR", "model_prob": 0.05, "confidence_pct": 52,
                     "strength": "lean", "market_type": "player_home_run"},
                ],
            }],
        })
    finally:
        mem.close()
    cfg = DashboardConfig(memory_path=mem_path,
                          ledger_path=str(tmp_path / "ledger.sqlite"))
    html = TestClient(create_app(cfg)).get("/mlb/live").text
    # Both columns present, one angle each, and the back appears before the fade
    # column header in source order (BACK column is rendered first).
    assert "▲ BACK (1)" in html and "▼ FADE (1)" in html
    assert "Slugger Sam" in html and "Cold Carl" in html
    assert html.index("Slugger Sam") < html.index("Cold Carl")


def test_board_shows_sized_bet_when_priced(tmp_path):
    mem_path = str(tmp_path / "memory.sqlite")
    mem = MarketMemory(mem_path)
    try:
        mem.system.set_system_state("mlb_live_board", {
            "as_of": 1_000_000.0, "unmatched_props": [],
            "games": [{
                "game_pk": 1, "home_team": "Pirates", "away_team": "Cubs",
                "state": "pregame", "game_datetime": "2026-06-20T23:05:00Z",
                "theses": [{
                    "player": "Value Vic", "side": "YES", "line": 2,
                    "threshold_mode": "at_least", "expected_display": "2.3 total bases",
                    "expected_stat": "total bases", "model_prob": 0.61,
                    "market_prob": 0.50, "edge_vs_market": 0.11, "ev_pct": 0.22,
                    "kelly_fraction": 0.04, "stake_units": 4.0,
                    "bet_recommended": True, "market_line": 1.5,
                    "market_type": "player_total_bases"}],
            }],
        })
    finally:
        mem.close()
    cfg = DashboardConfig(memory_path=mem_path,
                          ledger_path=str(tmp_path / "ledger.sqlite"))
    html = TestClient(create_app(cfg)).get("/mlb/live").text
    assert "💰 BET" in html
    assert "stake 4.0u" in html
    assert "edge 11" in html


def test_board_shows_per_game_data_health(tmp_path):
    mem_path = str(tmp_path / "memory.sqlite")
    mem = MarketMemory(mem_path)
    try:
        mem.system.set_system_state("mlb_live_board", {
            "as_of": 1_000_000.0, "unmatched_props": [],
            "games": [{
                "game_pk": 1, "home_team": "Pirates", "away_team": "Cubs",
                "state": "pregame", "game_datetime": "2026-06-20T23:05:00Z",
                "data_health": {
                    "summary": "⚠ blocked: Statcast (Savant)",
                    "all_ok": False, "blocked": ["Statcast (Savant)"],
                    "rows": [
                        {"source": "MLB Stats API", "ok": True, "detail": "x"},
                        {"source": "Statcast (Savant)", "ok": False, "detail": "y"}],
                },
            }],
        })
    finally:
        mem.close()
    cfg = DashboardConfig(memory_path=mem_path,
                          ledger_path=str(tmp_path / "ledger.sqlite"))
    html = TestClient(create_app(cfg)).get("/mlb/live").text
    assert "blocked: Statcast (Savant)" in html
    assert "⛔" in html and "MLB Stats API" in html


def test_live_page_renders_best_bets_with_link_and_placement(tmp_path):
    board = {
        "as_of": 1_000_000.0,
        "games": [{
            "game_pk": 1, "home_team": "Pirates", "away_team": "Cubs",
            "venue": "PNC Park", "game_datetime": "2026-06-20T23:05:00Z",
            "state": "pregame", "intel": [],
            "actionable_props": [{
                "market_id": "KXMLBSO-1", "player": "Paul Skenes",
                "label": "Pitcher Strikeouts O/U", "line": 6.5, "direction": "YES",
                "model_prob": 0.63, "net_edge": 0.21, "confidence": 0.7,
                "actionable": True,
                "summary": "Elite K arm vs a whiff-prone lineup.",
                "placement": "To place it: open this market on Kalshi, choose the YES side, and buy at about 42¢ per contract — each winning contract pays out $1.",
                "kalshi_url": "https://kalshi.com/markets/kxmlbks/e1"}],
            "props": [],
        }],
        "unmatched_props": [],
        "top_candidates": [{
            "market_id": "KXMLBSO-1", "player": "Paul Skenes",
            "label": "Pitcher Strikeouts O/U", "line": 6.5, "direction": "YES",
            "model_prob": 0.63, "net_edge": 0.21, "confidence": 0.7,
            "matched_game_pk": 1,
            "summary": "Elite K arm vs a whiff-prone lineup.",
            "placement": "To place it: open this market on Kalshi, choose the YES side, and buy at about 42¢ per contract — each winning contract pays out $1.",
            "kalshi_url": "https://kalshi.com/markets/kxmlbks/e1"}],
    }
    client = _client(tmp_path, board=board)
    r = client.get("/mlb/live")
    assert r.status_code == 200
    assert "Today's best bets" in r.text
    assert "Bet on Kalshi" in r.text
    assert "kalshi.com/markets/kxmlbks/e1" in r.text
    assert "To place it:" in r.text
