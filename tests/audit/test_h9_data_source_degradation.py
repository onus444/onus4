"""Auditor H9: a data source that fails on >50% of its recent consults is
surfaced as a data_source suggestion; legitimate empty states don't count."""

from audit.sampler import _h9_data_source_degradation
from store.market_memory import MarketMemory


def _meta(source, empty_reason=None):
    return {"source": source, "fetched_at": "2026-06-15T00:00:00Z",
            "is_empty": empty_reason is not None,
            "empty_reason": empty_reason or "ok", "empty_detail": "",
            "cache_hit": False}


def _record(mem, market_id, consulted):
    mem.record_decision(
        market_id=market_id, niche="mlb", direction="YES", probability=0.6,
        confidence=0.5, data_sources_consulted=consulted)


def _mem():
    return MarketMemory(":memory:")


def test_degraded_source_is_flagged():
    mem = _mem()
    try:
        # 10 consults of mlb_stats_api, 8 failed (source_unavailable / empty).
        for i in range(8):
            _record(mem, f"M-bad-{i}", [_meta("mlb_stats_api",
                                              "source_unavailable")])
        for i in range(2):
            _record(mem, f"M-ok-{i}", [_meta("mlb_stats_api")])
        out = _h9_data_source_degradation(mem)
        assert len(out) == 1
        s = out[0]
        assert s.category == "data_source"
        assert "mlb_stats_api" in s.title
        assert s.affected_module == "data_sources/mlb_stats_api.py"
    finally:
        mem.close()


def test_legitimate_empty_states_do_not_count():
    mem = _mem()
    try:
        # 10 consults, all "season_no_data_yet"/"entity_not_found" — not faults.
        for i in range(5):
            _record(mem, f"M-{i}", [_meta("mlb_stats_api", "season_no_data_yet")])
        for i in range(5, 10):
            _record(mem, f"M-{i}", [_meta("mlb_stats_api", "entity_not_found")])
        assert _h9_data_source_degradation(mem) == []
    finally:
        mem.close()


def test_below_min_samples_is_ignored():
    mem = _mem()
    try:
        for i in range(3):
            _record(mem, f"M-{i}", [_meta("espn_api", "source_unavailable")])
        assert _h9_data_source_degradation(mem) == []
    finally:
        mem.close()
