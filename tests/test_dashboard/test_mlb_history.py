"""The /mlb/history angle report card: past days' angles graded ✅/❌ against the
box score, with the expected metric each was built on."""

from fastapi.testclient import TestClient

from dashboard.app import create_app
from dashboard.config import DashboardConfig
from store.market_memory import MarketMemory


def _seed(mem):
    repo = mem.mlb_thesis
    repo.record({"game_pk": 1, "player": "Aaron Judge", "player_id": 99,
                 "market_type": "player_home_run", "line": 1,
                 "threshold_mode": "at_least", "side": "YES",
                 "model_prob": 0.30, "baseline": 0.11, "conviction": 0.15,
                 "confidence": 0.70, "edge": 0.19, "date_ct": "2026-06-22",
                 "opposing_pitcher": "Some Arm",
                 "evidence": {"expected_hr": 0.45}})
    repo.record({"game_pk": 1, "player": "Samad Taylor", "player_id": 88,
                 "market_type": "player_total_bases", "line": 2,
                 "threshold_mode": "at_least", "side": "YES",
                 "model_prob": 0.42, "baseline": 0.40, "conviction": 0.02,
                 "confidence": 0.50, "edge": 0.02, "date_ct": "2026-06-22",
                 "evidence": {"expected_total_bases": 1.1}})
    for r in repo.pending_for_game(1):
        if r["player"] == "Aaron Judge":
            repo.settle(r["id"], True, 1.0)       # homered → ✅
        else:
            repo.settle(r["id"], False, 0.0)      # 0 bases → ❌


def _client(tmp_path):
    mem_path = str(tmp_path / "memory.sqlite")
    mem = MarketMemory(mem_path)
    try:
        _seed(mem)
    finally:
        mem.close()
    cfg = DashboardConfig(memory_path=mem_path,
                          ledger_path=str(tmp_path / "ledger.sqlite"))
    return TestClient(create_app(cfg))


def test_history_page_grades_each_angle(tmp_path):
    r = _client(tmp_path).get("/mlb/history")
    assert r.status_code == 200
    assert "Angle Report Card" in r.text
    assert "2026-06-22" in r.text
    # Both angles, the expected metric they were built on, and the verdicts.
    assert "Aaron Judge" in r.text and "Samad Taylor" in r.text
    assert "0.5 HR" in r.text                      # Judge expected (0.45 → 0.5)
    assert "1.1 total bases" in r.text             # Taylor expected
    assert "✅" in r.text and "❌" in r.text         # graded outcomes
    assert "50%" in r.text                         # 1 of 2 correct


def test_history_surfaces_data_wishlist(tmp_path):
    mem_path = str(tmp_path / "memory.sqlite")
    mem = MarketMemory(mem_path)
    try:
        repo = mem.mlb_thesis
        # Three angles missing Statcast, one also missing umpire → Statcast tops.
        for i, flags in enumerate([
                ["thin_enrichment:statcast,umpire"],
                ["thin_enrichment:statcast"],
                ["thin_enrichment:statcast"]]):
            repo.record({"game_pk": 1, "player": f"P{i}", "player_id": i,
                         "market_type": "player_hits", "line": 1,
                         "threshold_mode": "at_least", "side": "YES",
                         "model_prob": 0.5, "baseline": 0.4, "conviction": 0.1,
                         "confidence": 0.5, "edge": 0.1, "date_ct": "2026-06-22",
                         "evidence": {"validation_flags": flags}})
    finally:
        mem.close()
    cfg = DashboardConfig(memory_path=mem_path,
                          ledger_path=str(tmp_path / "ledger.sqlite"))
    r = TestClient(create_app(cfg)).get("/mlb/history")
    assert r.status_code == 200
    assert "Data wishlist" in r.text
    assert "statcast" in r.text and "100%" in r.text     # all 3 missing statcast


def test_history_empty_when_no_angles(tmp_path):
    mem_path = str(tmp_path / "memory.sqlite")
    MarketMemory(mem_path).close()
    cfg = DashboardConfig(memory_path=mem_path,
                          ledger_path=str(tmp_path / "ledger.sqlite"))
    r = TestClient(create_app(cfg)).get("/mlb/history")
    assert r.status_code == 200
    assert "No recorded angles yet" in r.text
