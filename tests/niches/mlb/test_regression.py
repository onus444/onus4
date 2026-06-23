"""xStats regression signal: expected-vs-observed mean-reversion, the value finder."""

import types

from niches.mlb.regression import (agrees_with_side, regression_patch,
                                    regression_signal)


def _profile(xslg, slg, pa=400, player="Slumping Sam"):
    return {"player": player, "xslg": xslg, "obs_slg": slg, "pa": pa,
            "xba": 0.300, "obs_ba": 0.300}


def test_due_up_when_expected_well_above_actual():
    sig = regression_signal(_profile(0.520, 0.420), "player_total_bases")
    assert sig["regression_due"] == "up"
    assert sig["regression_strength"] == "strong"      # 0.10 gap
    assert sig["regression_delta"] == 0.10
    assert "due to climb" in sig["regression_note"]


def test_due_down_when_running_hot():
    sig = regression_signal(_profile(0.380, 0.460), "player_total_bases")
    assert sig["regression_due"] == "down"
    assert "due to cool" in sig["regression_note"]


def test_small_gap_or_thin_sample_yields_nothing():
    assert regression_signal(_profile(0.450, 0.440), "player_total_bases") == {}
    assert regression_signal(_profile(0.520, 0.420, pa=20),
                             "player_total_bases") == {}


def test_pitcher_props_have_no_batter_regression():
    assert regression_signal(_profile(0.520, 0.420), "player_strikeouts") == {}


def test_agrees_with_side():
    assert agrees_with_side("up", "YES") is True       # BACK an unlucky hitter
    assert agrees_with_side("up", "NO") is False
    assert agrees_with_side("down", "NO") is True       # FADE a hot hitter
    assert agrees_with_side(None, "YES") is None


def test_patch_reads_profile_from_source():
    src = types.SimpleNamespace(
        get_batter_statcast_profile=lambda name: _profile(0.520, 0.420))
    patch = regression_patch(
        {"market_type": "player_total_bases", "subject_player_name": "X"},
        {"pybaseball_source": src})
    assert patch["regression_due"] == "up"


def test_patch_empty_without_source():
    assert regression_patch(
        {"market_type": "player_hits", "subject_player_name": "X"}, {}) == {}


def test_hr_factor_blends_barrel_and_hard_hit():
    from niches.mlb.statcast_enrichment import _batter_hr_factor
    # Above-average barrel + elite hard-hit → a lift above barrel alone (values
    # chosen so neither hits the clamp).
    masher = _batter_hr_factor({"barrel_pct": 0.10, "hard_hit_pct": 0.55})
    barrel_only = _batter_hr_factor({"barrel_pct": 0.10})
    assert masher > 1.0 and masher > barrel_only
    # Weak contact pulls the factor below neutral.
    assert _batter_hr_factor({"barrel_pct": 0.04, "hard_hit_pct": 0.30}) < 1.0
    # No barrel profile → neutral via xwOBA fallback.
    assert _batter_hr_factor({"xwoba": 0.320}) == 1.0
