"""Stolen-base prop: per-game SB rate → P(1+ SB), and box-score settlement."""

import types

from niches.mlb.models.player_stolen_bases import MLBPlayerStolenBasesModel
from niches.mlb.thesis_outcomes import actual_value, thesis_won
from store.market_memory import MarketMemory


class _API:
    def get_batter_season_stats(self, pid, season=None):
        return {"SB": 40, "G": 130}        # a burner: ~0.31 SB/game


class _Know:
    def resolve_id(self, name, mlb_id=None, team_id=None, position=None):
        return mlb_id or 12345


def _ctx():
    mem = MarketMemory(":memory:")
    return mem, {"memory": mem, "mlb_stats_api": _API()}


def test_speedster_gets_a_real_steal_probability(monkeypatch):
    import niches.mlb.models.player_stolen_bases as mod
    monkeypatch.setattr(mod, "_knowledge", lambda ctx: _Know())
    mem, ctx = _ctx()
    try:
        market = types.SimpleNamespace(market_id="SB-1", venue="thesis")
        meta = {"subject_player_name": "Speedy Pete", "subject_player_id": 7,
                "threshold": 0.5, "threshold_mode": "over"}
        pred = MLBPlayerStolenBasesModel().predict(market, meta, ctx)
        assert pred is not None
        assert 0.20 < pred.quant_prob < 0.40       # ~1-e^-0.31
        assert pred.features["sb_per_game"] > 0.30
    finally:
        mem.close()


def test_abstains_without_steal_data(monkeypatch):
    import niches.mlb.models.player_stolen_bases as mod
    monkeypatch.setattr(mod, "_knowledge", lambda ctx: _Know())
    ctx = {"mlb_stats_api": types.SimpleNamespace(
        get_batter_season_stats=lambda pid, season=None: {"SB": 0, "G": 150})}
    market = types.SimpleNamespace(market_id="SB-2", venue="thesis")
    pred = MLBPlayerStolenBasesModel().predict(
        market, {"subject_player_name": "Slow Sam", "threshold": 0.5}, ctx)
    assert pred is None


def test_gates_out_non_base_stealers(monkeypatch):
    # 5 SB over 150 games (~0.03/game) is not a threat → no trivial fade angle.
    import niches.mlb.models.player_stolen_bases as mod
    monkeypatch.setattr(mod, "_knowledge", lambda ctx: _Know())
    ctx = {"mlb_stats_api": types.SimpleNamespace(
        get_batter_season_stats=lambda pid, season=None: {"SB": 5, "G": 150})}
    market = types.SimpleNamespace(market_id="SB-3", venue="thesis")
    pred = MLBPlayerStolenBasesModel().predict(
        market, {"subject_player_name": "Plodder Pat", "threshold": 0.5}, ctx)
    assert pred is None


def test_matchup_factors_refine_the_rate(monkeypatch):
    # The same burner with elite speed + a weak-armed catcher + a strong green
    # light prices HIGHER than on his season rate alone — and the factors land
    # in the feature stamp for the audit trail.
    import niches.mlb.models.player_stolen_bases as mod
    monkeypatch.setattr(mod, "_knowledge", lambda ctx: _Know())
    mem, ctx = _ctx()
    try:
        market = types.SimpleNamespace(market_id="SB-4", venue="thesis")
        base_meta = {"subject_player_name": "Speedy Pete",
                     "subject_player_id": 7, "threshold": 0.5,
                     "threshold_mode": "over"}
        plain = MLBPlayerStolenBasesModel().predict(market, base_meta, ctx)
        enriched_meta = {**base_meta,
                         "sprint_speed_fps": 30.0, "sb_speed_factor": 1.36,
                         "opp_catcher_name": "Weak Arm",
                         "opp_catcher_cs_pct": 0.10, "sb_catcher_factor": 1.12,
                         "sb_success_rate": 0.9, "sb_success_factor": 1.09}
        rich = MLBPlayerStolenBasesModel().predict(market, enriched_meta, ctx)
        assert rich.quant_prob > plain.quant_prob
        assert rich.features["sb_catcher_factor"] == 1.12
        assert rich.features["sprint_speed_fps"] == 30.0
        # Present layers count toward confidence (optional-feature coverage).
        assert rich.confidence > plain.confidence
    finally:
        mem.close()


def test_settlement_reads_stolen_bases_from_box():
    stats = {"batting": {"stolenBases": 2, "hits": 1}}
    assert actual_value("player_stolen_bases", stats) == 2.0
    # YES (1+ SB over 0.5) wins; the box shows 2.
    assert thesis_won("YES", 0.5, "over", 2.0) is True
    assert thesis_won("YES", 0.5, "over", 0.0) is False
