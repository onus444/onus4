"""The v2 factor modules, pure: per-stat opponent environment (each stat priced
off ITS OWN defense read), usage v2 (returning stars deflate, usage weights the
absorption), game script (blowout minutes haircut + total-pace nudge), schedule
context (rest/B2B/road), and home/away splits."""

from niches.basketball.game_script import (blowout_minutes_factor,
                                           expected_margin,
                                           league_average_total, match_game,
                                           total_pace_factor)
from niches.basketball.schedule_context import (rest_context, rest_factor,
                                                team_schedule)
from niches.basketball.splits import home_away_factor
from niches.basketball.stat_env import build_stat_env, stat_opponent_factor
from niches.basketball.usage_shift import (absorption_weight, is_returning,
                                           returning_factor, scaled_shift,
                                           usage_factor)


# ------------------------------------------------------------------ stat env
def _env():
    return build_stat_env(
        allowed={
            "Chicago Sky": {"pts": 90.0, "reb": 40.0, "ast": 24.0,
                            "fg3m": 10.0},
            "Seattle Storm": {"pts": 78.0, "reb": 30.0, "ast": 18.0,
                              "fg3m": 6.0},
            "Las Vegas Aces": {"pts": 84.0, "reb": 35.0, "ast": 21.0,
                               "fg3m": 8.0},
        },
        games_played={"Chicago Sky": 20, "Seattle Storm": 20,
                      "Las Vegas Aces": 20},
        dvp={"Chicago Sky": {"G": {"pts": 26.0, "ast": 12.0},
                             "F": {"pts": 18.0}},
             "Seattle Storm": {"G": {"pts": 20.0, "ast": 8.0},
                               "F": {"pts": 14.0}}})


def test_each_stat_gets_its_own_defense_read():
    env = _env()
    # The Sky allow the most rebounds → rebound props vs them lift; the Storm
    # allow the fewest → cut. POINTS allowed no longer drives rebounds.
    assert stat_opponent_factor(env, "Chicago Sky", "rebounds") > 1.05
    assert stat_opponent_factor(env, "Seattle Storm", "rebounds") < 0.95
    # Threes read threes allowed; assists read assists allowed.
    assert stat_opponent_factor(env, "Chicago Sky", "threes") > 1.05
    assert stat_opponent_factor(env, "Seattle Storm", "assists") < 0.97
    # And the reads DIFFER per stat for the same opponent — the whole point.
    sky = {s: stat_opponent_factor(env, "Chicago Sky", s)
           for s in ("points", "rebounds", "assists", "threes")}
    assert len(set(sky.values())) >= 3


def test_positional_refinement_and_bounds():
    env = _env()
    # The Sky bleed points to GUARDS specifically — a guard's points factor
    # exceeds a forward's against the same team.
    g = stat_opponent_factor(env, "Chicago Sky", "points", position="G")
    f = stat_opponent_factor(env, "Chicago Sky", "points", position="F")
    assert g > f
    # Everything stays inside the honest combined bounds.
    for stat in ("points", "rebounds", "assists", "threes", "pra"):
        for team in ("Chicago Sky", "Seattle Storm", "Las Vegas Aces"):
            assert 0.85 <= stat_opponent_factor(env, team, stat, "G") <= 1.15


def test_unknown_opponent_or_thin_sample_is_neutral():
    env = _env()
    assert stat_opponent_factor(env, "Toronto Tempo", "rebounds") == 1.0
    thin = build_stat_env(allowed={"X": {"reb": 50.0}}, games_played={"X": 2})
    assert stat_opponent_factor(thin, "X", "rebounds") == 1.0
    assert stat_opponent_factor(None, "Chicago Sky", "points") == 1.0


def test_pra_blends_its_components():
    env = _env()
    pra = stat_opponent_factor(env, "Chicago Sky", "pra")
    assert 1.0 < pra <= 1.15                    # everything lifts vs the Sky


# ------------------------------------------------------------------ usage v2
def test_returning_star_deflates_and_is_bounded():
    # A returning 20-ppg scorer on an 80-ppg team reclaims a real share.
    f = returning_factor(20.0, 80.0)
    assert 0.85 <= f < 1.0
    assert returning_factor(0.0, 80.0) == 1.0
    assert returning_factor(60.0, 80.0) == 0.85      # floored, share capped


def test_absorption_weight_scales_the_lift():
    lift = usage_factor(20.0, 80.0)                  # team-level lift > 1
    high = scaled_shift(lift, absorption_weight(0.28, 0.18))
    low = scaled_shift(lift, absorption_weight(0.10, 0.18))
    assert high > lift > low > 1.0
    assert absorption_weight(None, 0.18) == 1.0      # no usage data → uniform


def test_is_returning_detects_a_comeback():
    team_games = ["g9", "g8", "g7", "g6", "g5"]      # newest first
    played_early = [{"event_id": g, "min": 30, "pts": 15}
                    for g in ("g7", "g6", "g5", "g4", "g3")]
    assert is_returning(played_early, team_games) is True
    # Played last game → not returning.
    active = played_early + [{"event_id": "g9", "min": 30, "pts": 15}]
    assert is_returning(active, team_games) is False
    # Thin log → never fakes a return.
    assert is_returning(played_early[:2], team_games) is False


# ---------------------------------------------------------------- game script
def test_expected_margin_and_blowout_haircut():
    assert expected_margin(0.5) == 0.0
    big = expected_margin(0.90)
    assert 11.0 < big < 13.5              # ~a -11/-12 spread, sane for 90%
    # A 15-point expected margin cuts a 34-minute starter but not much of a
    # 12-minute bench player; a close game cuts nobody.
    starter = blowout_minutes_factor(15.0, 34.0)
    bench = blowout_minutes_factor(15.0, 12.0)
    assert starter < bench < 1.0
    assert blowout_minutes_factor(4.0, 34.0) == 1.0
    assert blowout_minutes_factor(40.0, 38.0) >= 0.90    # capped at -10%


def test_total_pace_factor_is_shrunk_and_clamped():
    assert total_pace_factor(175.0, 160.0) > 1.0
    assert total_pace_factor(140.0, 160.0) < 1.0
    assert 0.94 <= total_pace_factor(100.0, 200.0)       # clamped floor
    assert total_pace_factor(None, 160.0) == 1.0


def test_match_game_by_names_and_league_total():
    class _G:
        def __init__(self, h, a, ph, tp):
            self.home_team, self.away_team = h, a
            self.prob_home, self.prob_away = ph, 1 - ph
            self.total_point = tp

    board = [_G("Chicago Sky", "Seattle Storm", 0.65, 162.5),
             _G("Las Vegas Aces", "Dallas Wings", 0.80, 170.0)]
    rec = match_game(board, "chicago sky", "SEATTLE STORM")
    assert rec and rec["prob_home"] == 0.65 and rec["total_point"] == 162.5
    assert match_game(board, "Nope", "Seattle Storm") is None
    assert league_average_total(board) == 166.25


# ------------------------------------------------------------------ schedule
def test_rest_context_and_factor():
    book = team_schedule([
        ("2026-07-14", [{"home_team": "Chicago Sky", "away_team": "X"}]),
        ("2026-07-12", [{"home_team": "Y", "away_team": "Chicago Sky"}]),
        ("2026-07-10", [{"home_team": "Chicago Sky", "away_team": "Z"}]),
    ])
    ctx = rest_context(book, "Chicago Sky", "2026-07-15")
    assert ctx["days_rest"] == 1 and ctx["b2b"] is True
    assert ctx["three_in_four"] is True
    assert rest_factor(ctx) < 0.97                   # b2b AND 3-in-4 compound
    rested = rest_context(book, "Chicago Sky", "2026-07-18")
    assert rested["days_rest"] == 4 and rest_factor(rested) > 1.0
    # Unknown team → neutral, never a guessed penalty.
    assert rest_factor(rest_context(book, "Toronto Tempo", "2026-07-15")) == 1.0


def test_road_trip_counts_consecutive_away_games():
    book = team_schedule([
        ("2026-07-14", [{"home_team": "A", "away_team": "Storm"}]),
        ("2026-07-12", [{"home_team": "B", "away_team": "Storm"}]),
        ("2026-07-10", [{"home_team": "Storm", "away_team": "C"}]),
    ])
    ctx = rest_context(book, "Storm", "2026-07-15", today_home=False)
    assert ctx["road_trip"] == 3


# -------------------------------------------------------------------- splits
def test_home_away_split_needs_sample_and_stays_bounded():
    rows = ([{"min": 30, "pts": 20, "home": True} for _ in range(5)]
            + [{"min": 30, "pts": 12, "home": False} for _ in range(5)])
    at_home = home_away_factor(rows, True, "pts")
    on_road = home_away_factor(rows, False, "pts")
    assert at_home > 1.0 > on_road
    assert 0.94 <= on_road and at_home <= 1.06
    # Thin side, unknown venue, or unflagged rows → neutral.
    assert home_away_factor(rows[:6], True, "pts") == 1.0
    assert home_away_factor(rows, None, "pts") == 1.0
    assert home_away_factor([{"min": 30, "pts": 20}] * 10, True, "pts") == 1.0
