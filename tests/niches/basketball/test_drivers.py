"""The basketball prop drivers: minutes projection (the expected_ip of
basketball), per-minute rates + variance, the scoring-environment factor, and
the usage shift — all pure, all abstaining on thin data."""

import pytest

from niches.basketball.minutes import (per_minute_rate, project_minutes,
                                       stat_stddev)
from niches.basketball.pace_defense import (league_average_points,
                                            opponent_factor, team_env)
from niches.basketball.usage_shift import usage_factor, vacated_stat_pg


def _rows(mins_pts):
    return [{"min": m, "pts": p, "reb": 5, "ast": 3, "tpm": 1}
            for m, p in mins_pts]


# ------------------------------------------------------------------ minutes
def test_minutes_projection_is_recency_weighted_and_clamped():
    proj, n = project_minutes(_rows([(34, 20), (30, 15), (28, 12), (26, 10)]))
    assert n == 4
    assert 26 < proj < 34
    assert proj > 29.5                      # newest (34) counts most


def test_minutes_skips_dnps_and_abstains_thin():
    rows = [{"min": None, "pts": None}, {"min": 0, "pts": 0},
            {"min": 30, "pts": 12}, {"min": 28, "pts": 10}]
    proj, n = project_minutes(rows)
    assert proj is None and n == 2          # only 2 real games → abstain


def test_per_minute_rate_uses_totals_not_averages_of_ratios():
    rows = _rows([(30, 15), (10, 8), (20, 10)])   # 33 pts over 60 min
    assert per_minute_rate(rows, "pts") == pytest.approx(33 / 60)
    # One big night isn't a rate; two games isn't either — both abstain.
    assert per_minute_rate(_rows([(30, 15)]), "pts") is None
    assert per_minute_rate(_rows([(30, 15), (10, 8)]), "pts") is None


def test_stat_stddev_measures_the_players_own_spread():
    rows = _rows([(30, 10), (30, 14), (30, 18), (30, 22), (30, 26)])
    sd = stat_stddev(rows, "pts")
    assert sd == pytest.approx(6.324, abs=0.01)
    assert stat_stddev(rows[:3], "pts") is None       # below min_games


# ---------------------------------------------------------------- environment
def _finals():
    # Team 3 concedes a lot (90, 92); team 20 clamps (74, 76); 7/8 neutral-ish.
    return [
        {"home_team_id": 3, "away_team_id": 7, "home_score": 85,
         "away_score": 90},
        {"home_team_id": 8, "away_team_id": 3, "home_score": 92,
         "away_score": 80},
        {"home_team_id": 20, "away_team_id": 7, "home_score": 82,
         "away_score": 74},
        {"home_team_id": 8, "away_team_id": 20, "home_score": 76,
         "away_score": 79},
        {"home_team_id": 3, "away_team_id": 20, "home_score": 81,
         "away_score": 88},
        {"home_team_id": 7, "away_team_id": 8, "home_score": 84,
         "away_score": 83},
    ]


def test_team_env_and_opponent_factor_directions():
    env = team_env(_finals())
    assert env[3]["gp"] == 3 and league_average_points(env) is not None
    leaky = opponent_factor(env, 3)         # concedes 90/92/88 → lifts props
    stingy = opponent_factor(env, 20)       # concedes 74/76/81 → cuts props
    assert leaky > 1.0 > stingy
    assert 0.88 <= stingy < leaky <= 1.12   # bounded nudge, not a takeover


def test_opponent_factor_neutral_when_thin_or_unknown():
    env = team_env(_finals()[:2])           # team 20 unseen; others 1-2 gp
    assert opponent_factor(env, 20) == 1.0
    assert opponent_factor(env, None) == 1.0
    assert opponent_factor({}, 3) == 1.0


# --------------------------------------------------------------- usage shift
def test_usage_factor_scales_with_vacated_share_and_clamps():
    neutral = usage_factor(0.0, 82.0)
    small = usage_factor(8.0, 82.0)         # ~10% of scoring out
    big = usage_factor(20.0, 82.0)          # ~24% out
    assert neutral == 1.0
    assert 1.0 < small < big <= 1.20
    assert usage_factor(999.0, 82.0) == 1.20          # clamped
    assert usage_factor(10.0, None) == 1.0            # no team read → neutral


def test_vacated_stat_pg_sums_out_players_averages():
    logs = [_rows([(30, 16), (30, 14)]),     # 15 pts/g
            _rows([(25, 6), (25, 8)])]       # 7 pts/g
    assert vacated_stat_pg(logs, "pts") == pytest.approx(22.0)
    assert vacated_stat_pg([[]], "pts") == 0.0
