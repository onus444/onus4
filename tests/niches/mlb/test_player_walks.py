"""Batter walks prop: BB/PA Poisson pricing, the opposing starter's command
factor, the PA-level pair blend + 'pitches around him' flag, and settlement."""

import types

from niches.mlb.models.player_walks import MLBPlayerWalksModel
from niches.mlb.thesis_outcomes import actual_value, thesis_won
from niches.mlb.walk_matchup import walk_pair_patch
from store.market_memory import MarketMemory


class _API:
    def __init__(self, bb=60, pa=600, vs=None):
        self._bb, self._pa = bb, pa
        self._vs = vs

    def get_batter_season_stats(self, pid, season=None):
        return {"BB": self._bb, "PA": self._pa}

    def get_batter_vs_pitcher(self, batter_id, pitcher_id):
        return self._vs


class _Know:
    def resolve_id(self, name, mlb_id=None, team_id=None, position=None):
        return mlb_id or 12345


def _model_ctx(monkeypatch, api):
    import niches.mlb.models.player_walks as mod
    monkeypatch.setattr(mod, "_knowledge", lambda ctx: _Know())
    mem = MarketMemory(":memory:")
    return mem, {"memory": mem, "mlb_stats_api": api}


def _meta(**over):
    meta = {"subject_player_name": "Patient Pete", "subject_player_id": 7,
            "threshold": 0.5, "threshold_mode": "over"}
    meta.update(over)
    return meta


_MKT = types.SimpleNamespace(market_id="BB-1", venue="thesis")


# ------------------------------------------------------------------ the model
def test_disciplined_hitter_prices_a_real_walk_probability(monkeypatch):
    mem, ctx = _model_ctx(monkeypatch, _API(bb=90, pa=600))   # 15% BB/PA
    try:
        pred = MLBPlayerWalksModel().predict(_MKT, _meta(), ctx)
        assert pred is not None
        # lam ≈ 4.1 x 0.15 ≈ 0.62 → P(1+) ≈ 0.46
        assert 0.35 < pred.quant_prob < 0.55
        assert pred.features["bb_per_pa"] == 0.15
        assert pred.features["expected_walks"] > 0.5
    finally:
        mem.close()


def test_wild_opposing_starter_lifts_the_walk_rate(monkeypatch):
    mem, ctx = _model_ctx(monkeypatch, _API())
    try:
        plain = MLBPlayerWalksModel().predict(_MKT, _meta(), ctx)
        wild = MLBPlayerWalksModel().predict(
            _MKT, _meta(opp_pitcher_bb9=5.0), ctx)     # vs league ~3.1
        control = MLBPlayerWalksModel().predict(
            _MKT, _meta(opp_pitcher_bb9=1.6), ctx)     # a strike-thrower
        assert wild.quant_prob > plain.quant_prob > control.quant_prob
        assert wild.features["pitcher_factor"] > 1.3
        # The command layer counts toward confidence.
        assert wild.confidence > plain.confidence
    finally:
        mem.close()


def test_pair_history_blends_stronger_when_dense(monkeypatch):
    mem, ctx = _model_ctx(monkeypatch, _API(bb=48, pa=600))   # 8% baseline
    try:
        thin = MLBPlayerWalksModel().predict(
            _MKT, _meta(walk_pair_pa=4, walk_pair_bb_rate=0.5), ctx)
        dense = MLBPlayerWalksModel().predict(
            _MKT, _meta(walk_pair_pa=50, walk_pair_bb_rate=0.5), ctx)
        base = MLBPlayerWalksModel().predict(_MKT, _meta(), ctx)
        # A 50-PA pair record at a 50% walk rate moves the price a lot; a 4-PA
        # one barely moves it.
        assert dense.quant_prob > thin.quant_prob > base.quant_prob
        assert dense.features["walk_pair_weight"] > 0.6
        assert thin.features["walk_pair_weight"] < 0.15
    finally:
        mem.close()


def test_pitches_around_note_rides_the_rationale(monkeypatch):
    mem, ctx = _model_ctx(monkeypatch, _API())
    try:
        pred = MLBPlayerWalksModel().predict(
            _MKT, _meta(pitches_around_note="Ace has walked him 5 times in "
                                            "12 career PA — pitches around "
                                            "him",
                        pitches_around_flag=True,
                        walk_pair_pa=12, walk_pair_bb_rate=0.42), ctx)
        assert "pitches around him" in pred.rationale
        assert pred.features["pitches_around_flag"] is True
    finally:
        mem.close()


def test_abstains_on_a_thin_season_sample(monkeypatch):
    mem, ctx = _model_ctx(monkeypatch, _API(bb=5, pa=40))     # < 60 PA floor
    try:
        assert MLBPlayerWalksModel().predict(_MKT, _meta(), ctx) is None
    finally:
        mem.close()


# ---------------------------------------------------------- pair enrichment
def _pair_meta(**over):
    meta = {"market_type": "player_walks", "subject_player_id": 7,
            "probable_pitcher_opponent_id": 99,
            "probable_pitcher_opponent": "Nibbler Nick"}
    meta.update(over)
    return meta


def test_pair_patch_reads_the_career_record():
    api = _API(bb=48, pa=600, vs={"PA": 20, "BB": 2})
    patch = walk_pair_patch(_pair_meta(), {"mlb_stats_api": api})
    assert patch["walk_pair_pa"] == 20
    assert patch["walk_pair_bb"] == 2
    assert patch["walk_pair_bb_rate"] == 0.1
    # 10% vs an 8% baseline is broad plate discipline, not avoidance.
    assert "pitches_around_flag" not in patch


def test_pitches_around_flag_fires_on_a_material_dense_gap():
    # 5 walks in 12 PA (42%) vs an 8% baseline: ratio and margin both clear.
    api = _API(bb=48, pa=600, vs={"PA": 12, "BB": 5})
    patch = walk_pair_patch(_pair_meta(), {"mlb_stats_api": api})
    assert patch["pitches_around_flag"] is True
    assert "Nibbler Nick has walked him 5 times in 12 career PA" \
        in patch["pitches_around_note"]
    assert "pitches around him" in patch["pitches_around_note"]


def test_flag_needs_an_adequate_sample():
    # Same 42% rate but only 8 PA — no claim on a tiny sample.
    api = _API(bb=48, pa=600, vs={"PA": 8, "BB": 3})
    patch = walk_pair_patch(_pair_meta(), {"mlb_stats_api": api})
    assert "pitches_around_flag" not in patch
    assert patch["walk_pair_pa"] == 8                 # the raw record still rides


def test_pair_patch_is_a_noop_for_other_types_and_unmet_pairs():
    api = _API(vs={"PA": 20, "BB": 3})
    assert walk_pair_patch(_pair_meta(market_type="player_hits"),
                           {"mlb_stats_api": api}) == {}
    assert walk_pair_patch(_pair_meta(probable_pitcher_opponent_id=None),
                           {"mlb_stats_api": api}) == {}
    never_met = _API(vs=None)
    assert walk_pair_patch(_pair_meta(), {"mlb_stats_api": never_met}) == {}


# ---------------------------------------------------------------- settlement
def test_settlement_reads_walks_from_the_box():
    stats = {"batting": {"baseOnBalls": 2, "hits": 1}}
    assert actual_value("player_walks", stats) == 2.0
    assert thesis_won("YES", 0.5, "over", 2.0) is True
    assert thesis_won("NO", 0.5, "over", 0.0) is True
