"""Basketball pricing + vocabulary: Poisson tails for counts, the player's own
normal tail for points/PRA, and the league-namespaced label maps."""

import pytest

from niches.basketball.labels import BasketballLabels
from niches.basketball.league import WNBA
from niches.basketball.models import expected_value, prob_over


# ------------------------------------------------------------------ models
def test_expected_value_multiplies_the_drivers():
    assert expected_value(0.55, 30, 1.05, 1.08) == pytest.approx(
        0.55 * 30 * 1.05 * 1.08)
    assert expected_value(None, 30) is None            # abstain, not guess
    assert expected_value(0.5, None) is None


def test_count_stats_price_poisson_and_scale_with_mean():
    lo = prob_over("threes", 1.1, 1.5)
    hi = prob_over("threes", 2.4, 1.5)
    assert 0.03 <= lo < hi <= 0.97
    assert prob_over("assists", 4.2, 3.5) > 0.5        # projects over the line
    assert prob_over("rebounds", None, 8.5) is None    # no projection → abstain


def test_points_price_normal_with_the_players_own_spread():
    # Same 17-point projection at an 11.5 line: a steady player (sd 4) is a
    # much stronger over than a boom-bust one (sd 9).
    steady = prob_over("points", 17.0, 11.5, sd=4.0)
    volatile = prob_over("points", 17.0, 11.5, sd=9.0)
    assert steady > volatile > 0.5
    # No variance data → the conservative fraction-of-mean floor stands in.
    assert prob_over("points", 17.0, 11.5, sd=None) is not None


def test_pra_prices_normal_too():
    p = prob_over("pra", 31.0, 29.5, sd=6.0)
    assert 0.5 < p < 0.7                                # modest over lean


# ------------------------------------------------------------------ labels
def test_labels_are_league_namespaced_and_mapped():
    labels = BasketballLabels(WNBA)
    assert "wnba_player_points" in labels.market_types
    assert labels.odds_api_key("wnba_player_points") == "player_points"
    assert labels.odds_api_keys()["wnba_player_threes"] == "player_threes"
    assert labels.stat_noun("wnba_player_pra") == "pts+reb+ast"
    assert labels.bet_type_label("wnba_player_points") == "WNBA Player Points"
    assert labels.stat_of("player_strikeouts") is None  # never claims MLB's


def test_actual_value_reads_the_box_line_and_pra_sums():
    labels = BasketballLabels(WNBA)
    box = {"pts": 17.0, "reb": 8.0, "ast": 3.0, "tpm": 1.0}
    assert labels.actual_value("wnba_player_points", box) == 17.0
    assert labels.actual_value("wnba_player_pra", box) == 28.0
    # A missing component abstains the combo rather than under-counting.
    assert labels.actual_value("wnba_player_pra", {"pts": 17.0}) is None
    assert labels.actual_value("wnba_player_points", None) is None


def test_call_label_is_side_aware():
    labels = BasketballLabels(WNBA)
    card = {"player": "Nneka Ogwumike", "market_type": "wnba_player_points",
            "side": "NO", "line": 11.5, "threshold_mode": "over"}
    assert labels.angle_call_label(card) == \
        "Nneka Ogwumike under 11.5 points"
