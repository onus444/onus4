"""Sprint 15 migrations add the data-source provenance columns and round-trip a
decision's canonical provenance."""

from store.ledger import Ledger
from store.market_memory import MarketMemory


def _cols(conn_query, table):
    return {r["name"] for r in conn_query(f"PRAGMA table_info({table})")}


def test_market_decisions_has_provenance_column(tmp_path):
    mem = MarketMemory(str(tmp_path / "mem.sqlite"))
    try:
        cols = _cols(mem._query, "market_decisions")
        assert "data_sources_consulted_json" in cols
    finally:
        mem.close()


def test_predictions_ledger_has_provenance_column(tmp_path):
    led = Ledger(str(tmp_path / "led.sqlite"))
    try:
        cols = _cols(led._query, "predictions")
        assert "data_sources_consulted_json" in cols
    finally:
        led.close()


def test_decision_provenance_round_trips(tmp_path):
    mem = MarketMemory(str(tmp_path / "mem.sqlite"))
    try:
        meta = [{"source": "mlb_stats_api", "is_empty": True,
                 "empty_reason": "season_no_data_yet", "empty_detail": "",
                 "fetched_at": "2026-06-15T00:00:00Z", "cache_hit": False}]
        did = mem.record_decision(
            market_id="KX-1", niche="mlb", direction="YES", probability=0.6,
            confidence=0.5, data_sources_consulted=meta)
        assert did > 0
        latest = mem.get_latest_decision("KX-1")
        assert latest["data_sources_consulted"][0]["source"] == "mlb_stats_api"
        assert latest["data_sources_consulted"][0]["empty_reason"] == \
            "season_no_data_yet"
        # And the recent-decisions reader (H9's source) sees it too.
        recent = mem.get_recent_decisions(limit=10)
        assert recent and recent[0]["data_sources_consulted"][0]["source"] == \
            "mlb_stats_api"
    finally:
        mem.close()
