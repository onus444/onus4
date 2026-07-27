"""The provisional-read bargain: a batter prop may be published on an assumed
plate-appearance count, but only because the confirmed lineup RETRACTS it when
it turns out he isn't playing.

Abstaining at build time and pulling a live card are different things. Only
the second protects somebody who already unlocked the angle.
"""

from niches.mlb.expected_pa import DEFAULT_PA_PER_GAME, resolve
from niches.mlb.lineup_retraction import (contradicted_angle_ids, is_readable,
                                          lineup_player_keys)


def _lineup(home, away, confirmed=True):
    return {"confirmed": confirmed,
            "home": {"batting_order": [{"name": n, "order": i + 1}
                                       for i, n in enumerate(home)]},
            "away": {"batting_order": [{"name": n, "order": i + 1}
                                       for i, n in enumerate(away)]}}


def _angle(player, market_type="player_hits", aid=1, invalidated=False):
    return {"angle_id": aid, "player": player, "market_type": market_type,
            "invalidated": invalidated}


# ------------------------------------------------------- the expected-PA read

def test_a_measured_plate_appearance_count_is_reported_as_measured():
    pa, assumed = resolve({"expected_pa": 4.8})
    assert pa == 4.8 and assumed is False


def test_a_missing_count_falls_back_but_says_so():
    """Publishing on the league-typical figure is allowed here — publishing it
    SILENTLY is not (CLAUDE.md RULE 1 corollary 3)."""
    pa, assumed = resolve({})
    assert pa == DEFAULT_PA_PER_GAME and assumed is True
    assert resolve({"expected_pa": "junk"})[1] is True


def test_a_real_zero_is_respected_not_replaced():
    """The truthiness bug this replaced: `metadata.get("expected_pa") or 4.1`
    turned "we expect him not to bat" into "we expect four trips"."""
    pa, assumed = resolve({"expected_pa": 0.0})
    assert pa == 0.0 and assumed is False


# ---------------------------------------------------------- the retraction

def test_a_batter_absent_from_the_confirmed_lineup_is_retracted():
    lineup = _lineup(["Aaron Judge", "Juan Soto"], ["Mookie Betts"])
    published = [_angle("Aaron Judge", aid=1), _angle("Benched Guy", aid=2)]
    assert contradicted_angle_ids(lineup, published) == [2]


def test_the_name_match_survives_accents_and_suffixes():
    lineup = _lineup(["José Ramírez"], ["Ronald Acuña Jr."])
    published = [_angle("Jose Ramirez", aid=1), _angle("Ronald Acuna", aid=2)]
    assert contradicted_angle_ids(lineup, published) == []


def test_pitcher_props_are_left_alone():
    """A starter's scratch is a different question, handled separately — this
    module must not double-void it off a batting order he was never in."""
    lineup = _lineup(["Aaron Judge"], ["Mookie Betts"])
    published = [_angle("Gerrit Cole", market_type="player_strikeouts", aid=9)]
    assert contradicted_angle_ids(lineup, published) == []


def test_an_unusable_lineup_voids_nothing():
    """An absent signal is not evidence of absence. Anything less than a
    confirmed, fully-readable lineup must stay silent rather than void a board."""
    published = [_angle("Aaron Judge", aid=1)]
    unconfirmed = _lineup(["Someone Else"], ["Another"], confirmed=False)
    half_posted = {"confirmed": True,
                   "home": {"batting_order": [{"name": "Someone Else"}]},
                   "away": {"batting_order": []}}
    for lineup in (None, {}, unconfirmed, half_posted):
        assert contradicted_angle_ids(lineup, published) == []
        assert is_readable(lineup) is False


def test_an_already_invalidated_angle_is_not_voided_twice():
    lineup = _lineup(["Aaron Judge"], ["Mookie Betts"])
    dead = [_angle("Benched Guy", aid=2, invalidated=True)]
    assert contradicted_angle_ids(lineup, dead) == []


def test_lineup_player_keys_reads_both_sides():
    keys = lineup_player_keys(_lineup(["Aaron Judge"], ["Mookie Betts"]))
    assert keys == {"aaron judge", "mookie betts"}
    assert lineup_player_keys(None) == set()
