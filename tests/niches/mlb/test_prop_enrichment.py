"""Tests for MLB prop enrichment modules (lineup, platoon, workload, rolling,
Statcast, umpire, game signals, reprice, composer)."""

import types

import pytest

from niches.mlb.game_signals import compute_fingerprint, fingerprint_changed
from niches.mlb.lineup import (expected_pa_from_lineup, is_scratched,
                               lineup_patch)
from niches.mlb.platoon import platoon_factor, platoon_patch
from niches.mlb.prop_enrichment import build_prop_enrichment_patch
from niches.mlb.reprice import check_and_queue_repredicts
from niches.mlb.rolling_form import blend_rate, rolling_form_patch
from niches.mlb.statcast_enrichment import statcast_patch
from niches.mlb.umpire_factors import umpire_k_factor, umpire_patch
from niches.mlb.workload import workload_patch
from niches.mlb.research_tools import MLBResearchTools
from store.market_memory import MarketMemory


def _lineup(confirmed=True, batter_id=592450, slot=3):
    return {
        "confirmed": confirmed,
        "home": {
            "pitcher_id": 694973,
            "batting_order": [
                {"order": slot, "player_id": batter_id, "name": "Aaron Judge"},
            ],
        },
        "away": {"pitcher_id": 592836, "batting_order": []},
    }


class _LineupAPI:
    def __init__(self):
        self.lineup = _lineup()

    def get_game_lineup(self, pk):
        return self.lineup

    def get_game_officials(self, pk):
        return [{"official_type": "Home Plate", "full_name": "Dan Bellino"}]

    def get_player_profile(self, pid):
        profiles = {
            592450: {"bats": "R", "throws": "R"},
            694973: {"bats": "R", "throws": "R"},
            592836: {"bats": "L", "throws": "L"},
        }
        return profiles.get(int(pid))

    def get_pitcher_recent_starts(self, pid, limit=5):
        return [
            {"ip": 6.0, "strikeouts": 8},
            {"ip": 5.2, "strikeouts": 7},
            {"ip": 6.1, "strikeouts": 9},
        ]

    def get_batter_recent_games(self, pid, limit=15):
        return [{"pa": 4, "hr": 1, "h": 2, "tb": 5},
                {"pa": 5, "hr": 0, "h": 1, "tb": 1}]


class _StatcastSource:
    def get_pitcher_statcast_profile(self, name):
        return {"xwoba": 0.300}        # Savant expected stats: no whiff

    def get_pitcher_arsenal(self, name):
        # Usage-weighted whiff = .6*.35 + .4*.20 = .29 → a K factor above neutral.
        return {"FF": {"usage": 0.6, "whiff_pct": 0.35},
                "SL": {"usage": 0.4, "whiff_pct": 0.20}}

    def get_batter_statcast_profile(self, name):
        return {"player": name, "barrel_pct": 0.12, "xwoba": 0.360,
                "xba": 0.300, "xslg": 0.520, "iso": 0.220,
                "obs_ba": 0.260, "obs_slg": 0.420, "pa": 400}


class _Meteo:
    def get_game_time_weather(self, lat, lng, gdt):
        return {"temperature_f": 72, "wind_speed_mph": 8,
                "precipitation_probability": 0.1}


def _ctx(api=None, config=None, statcast=None, meteo=None):
    return {
        "mlb_stats_api": api or _LineupAPI(),
        "pybaseball_source": statcast or _StatcastSource(),
        "open_meteo": meteo or _Meteo(),
        "config": config or types.SimpleNamespace(
            mlb_pitcher_rolling_starts=5,
            mlb_batter_rolling_games=15,
            mlb_rolling_blend_weight=0.35,
        ),
    }


def test_expected_pa_from_batting_order_slot():
    lineup = _lineup(slot=1)
    pa = expected_pa_from_lineup(lineup, 592450, "Aaron Judge", is_home=True)
    assert pa == 4.8


def test_lineup_patch_sets_pa_and_scratch():
    api = _LineupAPI()
    api.lineup = _lineup(confirmed=True, batter_id=999)
    game = {"game_id": 1, "matched_game_pk": 1}
    meta = {"market_type": "player_home_run", "subject_player_id": 592450,
            "is_home": True, "matched_game_pk": 1}
    patch = lineup_patch(game, meta, _ctx(api))
    assert patch["player_scratched"] is True
    assert patch["scratch_reason"] == "not_in_confirmed_lineup"
    assert is_scratched({**meta, **patch})

    api.lineup = _lineup(confirmed=True, batter_id=592450, slot=1)
    patch = lineup_patch(game, meta, _ctx(api))
    assert patch["expected_pa"] == 4.8
    assert not is_scratched({**meta, **patch})


def test_platoon_factor_same_and_opposite_hands():
    assert platoon_factor("L", "R") == pytest.approx(1.08)
    assert platoon_factor("L", "L") == pytest.approx(0.92)
    patch = platoon_patch(
        {"market_type": "player_home_run", "subject_player_id": 592450,
         "probable_pitcher_opponent_id": 592836},
        _ctx())
    assert patch["platoon_factor"] == pytest.approx(1.06)


class _SplitAPI(_LineupAPI):
    """A hitter who mashes LHP (vs-L OPS 1.000 over a big sample) on an overall
    .800 OPS — a real reverse-platoon edge the static table can't see."""
    def __init__(self, pa=320):
        super().__init__()
        self._pa = pa

    def get_batter_split_vs_hand(self, pid, hand, season=None):
        return {"hand": "vl", "pa": self._pa, "ops": 1.000}

    def get_batter_season_stats(self, pid, season=None):
        return {"OBP": 0.350, "SLG": 0.450}   # overall OPS 0.800


def test_platoon_uses_player_specific_split_on_big_sample():
    patch = platoon_patch(
        {"market_type": "player_total_bases", "subject_player_id": 592450,
         "probable_pitcher_opponent_id": 592836}, _ctx(api=_SplitAPI(pa=320)))
    # vs-L OPS 1.000 / overall .800 = 1.25 (clamped), big sample → well above the
    # structural R-vs-L 1.06.
    assert patch["platoon_factor"] > 1.10
    assert patch["batter_vs_hand_ops"] == 1.0
    assert patch["platoon_vs_hand_pa"] == 320


def test_platoon_small_sample_shrinks_toward_table():
    patch = platoon_patch(
        {"market_type": "player_total_bases", "subject_player_id": 592450,
         "probable_pitcher_opponent_id": 592836}, _ctx(api=_SplitAPI(pa=10)))
    # 10 PA carries little weight, so the factor stays close to structural 1.06.
    assert 1.05 < patch["platoon_factor"] < 1.12


def test_workload_projects_ip_from_recent_starts():
    patch = workload_patch(
        {"market_type": "player_strikeouts", "subject_player_id": 694973},
        _ctx())
    assert 5.0 <= patch["expected_ip"] <= 7.0
    assert patch["workload_starts"] == 3


def test_rolling_form_pitcher_and_batter():
    ctx = _ctx()
    k_patch = rolling_form_patch(
        {"market_type": "player_strikeouts", "subject_player_id": 694973},
        ctx)
    assert k_patch["rolling_k9"] > 0
    b_patch = rolling_form_patch(
        {"market_type": "player_hits", "subject_player_id": 592450}, ctx)
    assert b_patch["rolling_hit_rate"] > 0
    # Total bases gets recent power: tb (5+1) over pa (4+5) = 6/9.
    tb_patch = rolling_form_patch(
        {"market_type": "player_total_bases", "subject_player_id": 592450}, ctx)
    assert tb_patch["rolling_tb_rate"] == pytest.approx(6 / 9, abs=1e-4)
    assert blend_rate(0.10, 0.20, 0.5) == pytest.approx(0.15)


def test_statcast_and_umpire_patches():
    hr = statcast_patch(
        {"market_type": "player_home_run", "subject_player_name": "Aaron Judge"},
        _ctx())
    assert hr["statcast_hr_factor"] > 1.0
    # The K factor is restored from the arsenal's usage-weighted whiff (.29 vs
    # league .11) even though Savant's expected board carries no whiff.
    k = statcast_patch(
        {"market_type": "player_strikeouts", "subject_player_name": "Paul Skenes"},
        _ctx())
    assert k["statcast_k_factor"] > 1.0
    assert k["statcast_whiff_pct"] == 0.29
    # Total bases is now backed by expected slugging (xSLG 0.520 > league 0.400).
    tb = statcast_patch(
        {"market_type": "player_total_bases",
         "subject_player_name": "Aaron Judge"}, _ctx())
    assert tb["statcast_tb_factor"] > 1.0
    # Hits now leans on xBA (0.300 > league 0.245).
    hits = statcast_patch(
        {"market_type": "player_hits", "subject_player_name": "Aaron Judge"},
        _ctx())
    assert hits["statcast_hits_factor"] > 1.0
    ump = umpire_patch({"game_id": 1}, _ctx())
    assert ump["umpire_k_factor"] == pytest.approx(1.05)
    assert umpire_k_factor("Dan Bellino") == pytest.approx(1.05)


def test_game_signals_detects_lineup_change():
    ctx = _ctx()
    game = {"game_id": 1, "probable_pitcher_home_id": 1,
            "probable_pitcher_away_id": 2}
    meta = {"matched_game_pk": 1, "home_team_id": 147,
            "game_datetime": "2026-06-20T23:05:00Z"}
    fp1 = compute_fingerprint(game, meta, ctx)
    assert fp1.get("lineup")
    assert not fingerprint_changed(None, fp1)
    fp2 = {**fp1, "lineup": "changed"}
    assert fingerprint_changed(fp1, fp2)


def test_reprice_queues_on_fingerprint_change(config):
    mem = MarketMemory(":memory:")
    try:
        api = _LineupAPI()
        api.lineup = _lineup(confirmed=True, batter_id=592450)
        ctx = _ctx(api, config=config)
        slate = types.SimpleNamespace(
            games=lambda: [{"game_id": 1, "probable_pitcher_home_id": 1,
                            "probable_pitcher_away_id": 2}])
        followed = [{
            "market_id": "KXMLBHR-1",
            "metadata": {"market_type": "player_home_run",
                         "matched_game_pk": 1, "home_team_id": 147,
                         "game_datetime": "2026-06-20T23:05:00Z"},
        }]
        first = check_and_queue_repredicts(mem, slate, followed, ctx, config)
        assert first == []
        second = check_and_queue_repredicts(mem, slate, followed, ctx, config)
        assert second == []
        api.lineup = _lineup(confirmed=True, batter_id=592450, slot=5)
        api.lineup["home"]["batting_order"].append(
            {"order": 9, "player_id": 123456, "name": "Bench Guy"})
        third = check_and_queue_repredicts(mem, slate, followed, ctx, config)
        assert third == ["KXMLBHR-1"]
    finally:
        mem.close()


def test_prop_enrichment_composer_merges_layers():
    api = _LineupAPI()
    api.lineup = _lineup(confirmed=True, batter_id=592450, slot=3)
    game = {"game_id": 1, "matched_game_pk": 1}
    meta = {"market_type": "player_home_run", "subject_player_id": 592450,
            "subject_player_name": "Aaron Judge", "is_home": True,
            "probable_pitcher_opponent_id": 592836, "matched_game_pk": 1}
    patch = build_prop_enrichment_patch(game, meta, _ctx(api))
    assert patch["expected_pa"] == 4.5
    assert patch["platoon_factor"] > 1.0
    assert patch["statcast_hr_factor"] > 1.0
    assert patch["rolling_hr_rate"] > 0
    # xStats regression: xSLG .520 well above actual .420 → due to climb.
    assert patch["regression_due"] == "up"
    assert "due to climb" in patch["regression_note"]


def test_research_tool_get_confirmed_lineup():
    api = _LineupAPI()
    api.lineup = _lineup(confirmed=True, batter_id=592450, slot=2)
    tools = MLBResearchTools(resolver=None, source_getter=lambda n: api)
    out = tools.get_confirmed_lineup({"game_pk": 1})
    assert out["is_empty"] is False
    assert out["confirmed"] is True
    assert out["home"]["batting_order"][0]["slot"] == 2
