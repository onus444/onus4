"""The data-confidence dial: OFF by default (no verdicts reach the build);
when ON, pricing WITHOUT a proven load-bearing layer costs bounded confidence
— and layers the angle DOES have cost nothing."""

from store.market_memory import MarketMemory


def test_wnba_missing_proven_layer_costs_confidence_end_to_end():
    from tests.niches.basketball.test_thesis_v2_integration import (_GAME,
                                                                    _ctx)
    from niches.basketball.thesis import build_game_angles

    def _conf(angles, player="Rhyne Howard", mt="wnba_player_points"):
        return next(a.confidence for a in angles
                    if a.player == player and a.market_type == mt)

    base = build_game_angles(_GAME, _ctx())
    # The audit proved consensus_line load-bearing; this fixture prices from
    # gamelog fallback (no consensus) → the penalty applies.
    ctx = _ctx()
    ctx["data_audit_layers"] = [
        {"layer": "consensus_line", "verdict": "load_bearing"},
        {"layer": "gamelog", "verdict": "load_bearing"},   # present → free
        {"layer": "stat_env", "verdict": "inert"}]         # inert → never costs
    dialed = build_game_angles(_GAME, ctx)
    assert _conf(dialed) == round(_conf(base) - 0.03, 3)   # exactly one layer

    # Dial off (no ctx key) → untouched.
    assert _conf(build_game_angles(_GAME, _ctx())) == _conf(base)


def test_mlb_ctx_carries_layer_verdicts_only_when_the_flag_is_on():
    import types
    from niches.mlb.niche import MLBNiche
    mem = MarketMemory(":memory:")
    try:
        mem.system.set_system_state("mlb_data_audit", {
            "date_ct": "2026-07-19", "settled": 200,
            "layers": [{"layer": "consensus_line", "verdict": "load_bearing"}]})
        off = MLBNiche(config=types.SimpleNamespace())
        off.memory = mem
        assert off._data_audit_layers() == []              # default OFF

        on = MLBNiche(config=types.SimpleNamespace(
            mlb_data_confidence_enabled=True))
        on.memory = mem
        assert on._data_audit_layers() == [
            {"layer": "consensus_line", "verdict": "load_bearing"}]
    finally:
        mem.close()
