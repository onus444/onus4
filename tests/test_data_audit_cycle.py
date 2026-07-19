"""The once-daily data-audit run: computes one sport's layer report from the
settled evidence-joined sample, persists it under {sport}_data_audit, runs at
most once per Central day, and degrades to None without stores."""

from props_core.data_audit_cycle import run_data_audit_cycle
from store.market_memory import MarketMemory
from tests.test_attribution_cycle import _seed_settled


def test_cycle_persists_the_layer_report_and_guards_daily():
    mem = MarketMemory(":memory:")
    try:
        _seed_settled(mem, {"pace_factor": 1.1,
                            "layers_present": ["gamelog", "stat_env"]})
        state = run_data_audit_cycle(mem, sport="mlb")
        assert state is not None and state["settled"] == 1
        layers = {e["layer"] for e in state["layers"]}
        assert layers == {"gamelog", "stat_env"}
        # n=1 → honest counts, never a verdict.
        assert all("verdict" not in e for e in state["layers"])
        assert mem.system.get_system_state("mlb_data_audit") == state

        # Same day → the guard holds.
        assert run_data_audit_cycle(mem, sport="mlb") is None
    finally:
        mem.close()


def test_cycle_is_epoch_scoped_and_none_without_stores():
    mem = MarketMemory(":memory:")
    try:
        _seed_settled(mem, {"layers_present": ["gamelog"]})
        state = run_data_audit_cycle(mem, sport="wnba", epoch=2)
        assert state is not None and state["settled"] == 0    # wrong sport
    finally:
        mem.close()
    assert run_data_audit_cycle(None, sport="mlb") is None
