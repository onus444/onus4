"""Kalshi 'N+' at-least threshold semantics + the total-bases / H+R+RBI models."""

import math
import types

import pytest

from data_normalization.normalizers.mlb_stats_api import MLBStatsAPINormalizer
from niches.mlb.models.pitcher_strikeouts import MLBPitcherStrikeoutsModel
from niches.mlb.models.player_hits_runs_rbis import MLBPlayerHitsRunsRBIsModel
from niches.mlb.models.player_total_bases import MLBPlayerTotalBasesModel
from niches.mlb.models.poisson import (poisson_at_least, poisson_over,
                                       prob_for_threshold, tail_family)
from store.market_memory import MarketMemory


# ----------------------------------------------------- threshold semantics
def test_poisson_at_least_matches_one_minus_exp():
    lam = 0.27
    # P(X >= 1) for the HR yes/no event must equal 1 - e^-lambda exactly.
    assert poisson_at_least(lam, 1) == pytest.approx(1 - math.exp(-lam))
    assert poisson_at_least(lam, 0) == 1.0


def test_tail_family_is_monotone_and_distinct():
    # The bug this guards: for lambda=1.43, P(>=5)=0.030 and P(>=6)=0.008 — nested
    # lines read off ONE distribution must stay strictly ordered, not collapse to
    # an identical floored value.
    fam = tail_family(1.43, [5, 6, 7], mode="at_least")
    assert fam[5] > fam[6] > fam[7] > 0.0
    assert fam[5] == pytest.approx(prob_for_threshold(1.43, 5, "at_least"))
    # Even a fatter mean stays monotone across the whole family.
    fam2 = tail_family(6.0, [1, 2, 5, 9], mode="at_least")
    vals = [fam2[t] for t in (1, 2, 5, 9)]
    assert vals == sorted(vals, reverse=True)


def test_total_bases_floor_keeps_nested_tails_distinct():
    # The TB model floor must not collapse a genuine 6+ tail into the 5+ tail.
    from niches.mlb.models.player_total_bases import _PROB_FLOOR
    p5 = max(_PROB_FLOOR, prob_for_threshold(1.43, 5, "at_least"))
    p6 = max(_PROB_FLOOR, prob_for_threshold(1.43, 6, "at_least"))
    assert p6 < p5                        # distinct, not both floored to 0.03
    assert _PROB_FLOOR < 0.03


def test_at_least_is_one_higher_than_over():
    lam = 6.0
    # "9+" = P(X >= 9); "over 9" = P(X > 9) = P(X >= 10). At-least must be larger.
    at_least = prob_for_threshold(lam, 9, "at_least")
    over = prob_for_threshold(lam, 9, "over")
    assert at_least > over
    assert at_least == pytest.approx(poisson_over(lam, 8))
    assert over == pytest.approx(poisson_over(lam, 9))


def test_strikeouts_model_uses_at_least(monkeypatch):
    # Same lambda, the "N+" market must price YES higher than an "over N" line.
    mem = MarketMemory(":memory:")
    try:
        class _API:
            def get_player_id(self, name):
                return 694973

            def get_pitcher_season_stats(self, pid, season=None):
                return {"player_id": pid, "K9": 11.0, "IP": 90.0,
                        "games_started": 15}

        market = types.SimpleNamespace(market_id="KXMLBKS-1", venue="paper",
                                       yes_bid=None, yes_ask=None)
        ctx = {"memory": mem, "mlb_stats_api": _API(),
               "normalizers": {}, "data_sources_consulted": []}
        base = {"market_type": "player_strikeouts",
                "subject_player_name": "Paul Skenes", "threshold": 6}
        at_least = MLBPitcherStrikeoutsModel().predict(
            market, {**base, "threshold_mode": "at_least"}, ctx)
        over = MLBPitcherStrikeoutsModel().predict(
            market, {**base, "threshold_mode": "over"}, ctx)
        assert at_least.quant_prob > over.quant_prob
    finally:
        mem.close()


# ----------------------------------------------------- new models
class _BatAPI:
    def get_player_id(self, name):
        return {"Aaron Judge": 592450}.get(name)

    def get_batter_season_stats(self, pid, season=None):
        if pid == 592450:
            return {"player_id": pid, "season": 2026, "PA": 600, "H": 150,
                    "HR": 40, "AB": 500, "TB": 320, "R": 100, "RBI": 110}
        return None


def _market(mid="KXMLBTB-1"):
    return types.SimpleNamespace(market_id=mid, venue="paper",
                                 yes_bid=None, yes_ask=None)


def _ctx(mem, api):
    return {"memory": mem, "mlb_stats_api": api,
            "normalizers": {"mlb_stats_api": MLBStatsAPINormalizer(api)},
            "mlb_prop_consensus": None, "mlb_consensus_blend_weight": 0.4,
            "data_sources_consulted": []}


def test_total_bases_model_prices_from_rate():
    mem = MarketMemory(":memory:")
    try:
        meta = {"market_type": "player_total_bases",
                "subject_player_name": "Aaron Judge",
                "threshold": 2, "threshold_mode": "at_least"}
        pred = MLBPlayerTotalBasesModel().predict(_market(), meta, _ctx(mem, _BatAPI()))
        assert pred is not None
        # 4.1 PA * 0.533 TB/PA ~ 2.19 expected TB -> P(>=2) is a solid favorite.
        assert 0.5 < pred.quant_prob < 0.95
        assert pred.features["tb_per_pa"] == pytest.approx(320 / 600, abs=1e-4)
        assert pred.features["expected_total_bases"] > 1.5
    finally:
        mem.close()


def test_total_bases_abstains_without_threshold_or_rate():
    mem = MarketMemory(":memory:")
    try:
        api = _BatAPI()
        assert MLBPlayerTotalBasesModel().predict(
            _market(), {"market_type": "player_total_bases",
                        "subject_player_name": "Aaron Judge"}, _ctx(mem, api)) is None
        assert MLBPlayerTotalBasesModel().predict(
            _market(), {"market_type": "player_total_bases",
                        "subject_player_name": "Nobody", "threshold": 2},
            _ctx(mem, api)) is None
    finally:
        mem.close()


def test_hits_runs_rbis_model_prices_from_rate():
    mem = MarketMemory(":memory:")
    try:
        meta = {"market_type": "player_hits_runs_rbis",
                "subject_player_name": "Aaron Judge",
                "threshold": 3, "threshold_mode": "at_least"}
        pred = MLBPlayerHitsRunsRBIsModel().predict(
            _market("KXMLBHRR-1"), meta, _ctx(mem, _BatAPI()))
        assert pred is not None
        # (150+100+110)/600 = 0.6 per PA * 4.1 = ~2.46 expected -> P(>=3) plausible.
        assert 0.2 < pred.quant_prob < 0.9
        assert pred.features["hrr_per_pa"] == pytest.approx(360 / 600, abs=1e-4)
    finally:
        mem.close()
