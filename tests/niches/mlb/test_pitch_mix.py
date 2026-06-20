"""Pitch-mix (arsenal) matchup multipliers (#4)."""

import types

from niches.mlb.pitch_mix import pitch_mix_patch


class _Src:
    def __init__(self, arsenal=None, batter=None):
        self._arsenal = arsenal or {}
        self._batter = batter or {}

    def get_pitcher_arsenal(self, name, season=None):
        return self._arsenal

    def get_batter_pitch_type_rates(self, name, season=None):
        return self._batter


def _ctx(src):
    return {"pybaseball_source": src,
            "config": types.SimpleNamespace(mlb_pitch_mix_enabled=True)}


def test_high_whiff_arsenal_lifts_k_factor():
    arsenal = {"FF": {"usage": 0.5, "whiff_pct": 0.30},
               "SL": {"usage": 0.5, "whiff_pct": 0.40}}
    patch = pitch_mix_patch(
        {"market_type": "player_strikeouts", "subject_player_name": "Spencer"},
        _ctx(_Src(arsenal)))
    assert patch["pitch_mix_k_factor"] > 1.0
    assert patch["pitch_mix_arsenal_whiff"] == 0.35


def test_low_whiff_arsenal_lowers_k_factor():
    arsenal = {"FF": {"usage": 1.0, "whiff_pct": 0.12}}
    patch = pitch_mix_patch(
        {"market_type": "player_strikeouts", "subject_player_name": "Contact Guy"},
        _ctx(_Src(arsenal)))
    assert patch["pitch_mix_k_factor"] < 1.0


def test_empty_arsenal_stamps_nothing():
    patch = pitch_mix_patch(
        {"market_type": "player_strikeouts", "subject_player_name": "Unknown"},
        _ctx(_Src({})))
    assert patch == {}


def test_disabled_by_config():
    arsenal = {"FF": {"usage": 1.0, "whiff_pct": 0.30}}
    ctx = {"pybaseball_source": _Src(arsenal),
           "config": types.SimpleNamespace(mlb_pitch_mix_enabled=False)}
    assert pitch_mix_patch(
        {"market_type": "player_strikeouts",
         "subject_player_name": "Spencer"}, ctx) == {}


def test_batter_pitch_mix_high_whiff_exposure_lowers_hr():
    arsenal = {"SL": {"usage": 0.6, "whiff_pct": 0.40},
               "FF": {"usage": 0.4, "whiff_pct": 0.20}}
    batter = {"SL": {"whiff_pct": 0.45}, "FF": {"whiff_pct": 0.10}}
    patch = pitch_mix_patch(
        {"market_type": "player_home_run", "subject_player_name": "Batter",
         "probable_pitcher_opponent": "Slider Guy"},
        _ctx(_Src(arsenal, batter)))
    assert "pitch_mix_hr_factor" in patch
    # Batter whiffs a lot vs this arsenal → factor below 1 (fewer balls in play).
    assert patch["pitch_mix_hr_factor"] < 1.0


def test_batter_pitch_mix_needs_both_sources():
    arsenal = {"SL": {"usage": 1.0, "whiff_pct": 0.40}}
    patch = pitch_mix_patch(
        {"market_type": "player_home_run", "subject_player_name": "Batter",
         "probable_pitcher_opponent": "Slider Guy"},
        _ctx(_Src(arsenal, {})))
    assert patch == {}
