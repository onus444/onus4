"""The 3-way game script: the draw is real information, dominance lifts an
attacker's volume while it SUPPRESSES his keeper's, and every factor degrades
to neutral when the board is cold."""

from niches.soccer.game_script import (attack_factor, implied_probs,
                                       saves_factor, supremacy, tempo_factor)

# The E0 probe's real board: Arsenal 1.13 / Draw 7.0 / Coventry 16.0.
_ARS = implied_probs(1.13, 7.0, 16.0)


def test_implied_probs_strip_the_vig_from_a_real_three_way_board():
    assert _ARS is not None
    assert abs(sum(_ARS.values()) - 1.0) < 1e-6      # normalized
    assert _ARS["home"] > 0.8                        # Arsenal heavy favourite
    assert _ARS["draw"] < 0.15 and _ARS["away"] < 0.10
    # A two-way read is not a soccer board.
    assert implied_probs(1.13, None, 16.0) is None
    assert implied_probs(1.13, 7.0, None) is None


def test_supremacy_is_signed_and_symmetric():
    assert supremacy(_ARS, is_home=True) > 0.75      # dominant
    assert supremacy(_ARS, is_home=False) < -0.75    # the mirror
    assert supremacy(None, is_home=True) == 0.0      # cold board → neutral


def test_dominance_lifts_attackers_but_busies_the_UNDERDOG_keeper():
    ars_attack = attack_factor(_ARS, is_home=True)
    cov_attack = attack_factor(_ARS, is_home=False)
    ars_saves = saves_factor(_ARS, is_home=True)
    cov_saves = saves_factor(_ARS, is_home=False)
    # Arsenal's forwards shoot more than Coventry's.
    assert ars_attack > cov_attack
    # But Coventry's keeper faces far more than Arsenal's — the asymmetry
    # that makes the saves prop predictable.
    assert cov_saves > ars_saves
    assert cov_saves > cov_attack


def test_tempo_reads_the_total_and_the_draw_price_suppresses_volume():
    assert tempo_factor(2.75) == 1.0                 # league average → neutral
    assert tempo_factor(3.75) > 1.0                  # a hot total lifts
    assert tempo_factor(1.75) < 1.0                  # a cagey total trims
    assert tempo_factor(None) == 1.0

    even = {"home": 0.37, "draw": 0.26, "away": 0.37}    # typical draw price
    cagey = {"home": 0.30, "draw": 0.40, "away": 0.30}   # market says tight
    assert attack_factor(cagey, True) < attack_factor(even, True)


def test_a_cold_board_never_invents_a_script():
    assert attack_factor(None, True) == 1.0
    assert saves_factor(None, False) == 1.0
    assert attack_factor(None, True, total_point=None) == 1.0


def test_factors_stay_bounded_even_on_an_extreme_board():
    absurd = {"home": 0.97, "draw": 0.02, "away": 0.01}
    for f in (attack_factor(absurd, True, 6.0),
              saves_factor(absurd, False, 6.0),
              attack_factor(absurd, False, 0.5)):
        assert 0.80 <= f <= 1.25
