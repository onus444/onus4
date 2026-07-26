"""The EPL model core: expected minutes (soccer's dominant risk — rotation,
availability, congestion), per-90 rates shrunk toward positional baselines so
matchday 1 is honest, and the Poisson prop math including the keeper-saves
and anytime-goalscorer shapes."""

from niches.soccer.minutes import (expected_minutes, is_congested,
                                   minutes_share)
from niches.soccer.models import (expected_count, expected_saves,
                                  penalty_boost, prob_anytime_goal, prob_over,
                                  save_rate)
from niches.soccer.priors import (baseline_rate, blended_rate, per90,
                                  shrunk_rate)


# ------------------------------------------------------------------- minutes
def test_an_unavailable_player_has_no_minutes_and_therefore_no_prop():
    assert expected_minutes(availability="out", avg_minutes=90.0) == 0.0
    # …which zeroes the share, which makes every λ built on it None.
    assert minutes_share(0.0) == 0.0
    assert expected_count(2.5, minutes_share(0.0)) is None


def test_role_separates_a_nailed_starter_from_an_impact_sub():
    starter = expected_minutes(avg_minutes=88.0, start_rate=1.0)
    sub = expected_minutes(avg_minutes=22.0, start_rate=0.05)
    assert starter > 80 and sub < 30
    # Same season totals shape, completely different props.
    assert minutes_share(starter) > 3 * minutes_share(sub)


def test_doubtful_and_stated_chance_scale_minutes_down():
    full = expected_minutes(avg_minutes=90.0, start_rate=1.0)
    doubtful = expected_minutes(availability="questionable",
                                avg_minutes=90.0, start_rate=1.0)
    stated = expected_minutes(availability="questionable", chance_next=25,
                              avg_minutes=90.0, start_rate=1.0)
    assert doubtful < full
    # The club's own stated chance is sharper than the generic doubt flag.
    assert stated < doubtful


def test_congestion_trims_a_heavy_starter_more_than_a_cameo_sub():
    s_free = expected_minutes(avg_minutes=90.0, start_rate=1.0)
    s_cong = expected_minutes(avg_minutes=90.0, start_rate=1.0,
                              congested=True)
    b_free = expected_minutes(avg_minutes=20.0, start_rate=0.0)
    b_cong = expected_minutes(avg_minutes=20.0, start_rate=0.0,
                              congested=True)
    assert s_cong < s_free
    assert (s_free - s_cong) > (b_free - b_cong)   # rotation hits the workhorse


def test_congestion_detection_reads_the_fixture_calendar():
    kickoff = "2026-08-22T14:00:00Z"
    midweek = ["2026-08-19T19:00:00Z"]              # 3 days before
    far = ["2026-08-30T14:00:00Z"]                  # 8 days later
    assert is_congested(kickoff, midweek) is True
    assert is_congested(kickoff, far) is False
    assert is_congested(kickoff, [kickoff]) is False   # itself doesn't count
    assert is_congested(None, midweek) is False        # cold clock → no invention


# --------------------------------------------------------------------- rates
def test_per90_abstains_on_a_cameo_sample():
    assert per90(2, 180) == 1.0
    assert per90(1, 20) is None            # 20 minutes is noise, not a rate


def test_rates_shrink_toward_the_positional_baseline_on_thin_samples():
    base = baseline_rate("shots", "FWD")            # 2.3 per 90
    # A striker with SIX shots in one appearance does not read as a 6.0/90
    # shooter — one match is 10% of a trustworthy sample, so he shrinks most
    # of the way back to the forward baseline.
    thin = shrunk_rate("shots", "FWD", total=6, minutes=90)
    assert thin < base + 0.5
    # The same rate sustained over a full season IS trusted.
    thick = shrunk_rate("shots", "FWD", total=180, minutes=2700)
    assert thick > 5.5
    assert thick > thin
    # A midfielder shrinks to the MIDFIELD baseline, not the striker's.
    assert shrunk_rate("shots", "MID", total=6, minutes=90) < thin


def test_prior_season_carries_the_cold_start_then_yields_to_this_season():
    # Matchday 1 (no current minutes) → essentially last season's rate.
    # Haaland's real probe numbers: 25.50 xG in 2953 minutes ≈ 0.78/90.
    cold = blended_rate("goal", "FWD", prior_total=25.5, prior_minutes=2953)
    assert 0.6 < cold < 0.9
    # By midseason a hot current sample pulls the estimate up.
    warm = blended_rate("goal", "FWD", current_total=15, current_minutes=1350,
                        prior_total=25.5, prior_minutes=2953)
    assert warm > cold
    # No data at all → the positional baseline, never a guess.
    assert blended_rate("shots", "MID") == baseline_rate("shots", "MID")


# --------------------------------------------------------------------- props
def test_shots_prop_prices_from_rate_minutes_and_environment():
    lam = expected_count(3.0, minutes_share(90.0))          # 3.0 per 90, full
    assert lam == 3.0
    p_over_25 = prob_over(lam, 2.5)
    assert 0.5 < p_over_25 < 0.7
    # A stingy opponent (0.8×) lowers both λ and the over's chance.
    lam_tough = expected_count(3.0, minutes_share(90.0), 0.8)
    assert lam_tough < lam and prob_over(lam_tough, 2.5) < p_over_25
    # Sixty minutes instead of ninety scales it honestly (two thirds).
    assert abs(expected_count(3.0, minutes_share(60.0)) - 2.0) < 0.01


def test_anytime_goalscorer_reads_the_zero_tail_and_the_penalty_role():
    lam = expected_count(0.78, minutes_share(90.0))          # elite striker
    p = prob_anytime_goal(lam)
    assert 0.4 < p < 0.6                                     # ~54%, sane
    # The designated penalty taker's spot kicks lift the scoring chance.
    boosted = penalty_boost(lam, True, team_pen_rate_per90=0.10)
    assert boosted > lam and prob_anytime_goal(boosted) > p
    # A non-taker is untouched.
    assert penalty_boost(lam, False) == lam


def test_keeper_saves_price_off_opponent_shots_on_target():
    # The user's exact intuition: saves = how often they shoot on target ×
    # how often he stops it.
    lam = expected_saves(opp_sot_per90=5.0, save_rate=0.72,
                         minutes_share=minutes_share(90.0))
    assert abs(lam - 3.6) < 0.01
    # A stingy defence in front of him limits the volume he faces.
    stingy = expected_saves(opp_sot_per90=5.0, save_rate=0.72,
                            minutes_share=1.0, defensive_env=0.85)
    assert stingy < lam
    # A benched keeper has no prop.
    assert expected_saves(opp_sot_per90=5.0, save_rate=0.72,
                          minutes_share=0.0) is None
    # An unknown save rate uses the league-typical share rather than a fluke.
    assert save_rate(3, 4) is None
    assert save_rate(72, 100) == 0.72


def test_every_model_abstains_rather_than_guessing():
    assert expected_count(None, 1.0) is None
    assert expected_count(2.0, None) is None
    assert prob_over(None, 2.5) is None
    assert prob_over(2.0, None) is None
    assert prob_anytime_goal(None) is None
    assert expected_saves(opp_sot_per90=None, save_rate=0.7,
                          minutes_share=1.0) is None


def test_probabilities_stay_inside_the_honest_clamp():
    huge = expected_count(9.0, 1.0)
    assert prob_over(huge, 0.5) <= 0.97
    tiny = expected_count(0.02, minutes_share(5.0))
    assert prob_anytime_goal(tiny) >= 0.03
