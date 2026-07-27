"""The per-stat opponent table: what a club concedes (an attacker's factor)
and what it produces (a keeper's workload). Two lenses, one accumulator, and
a cold store that leaves the model exactly where it was."""

import pytest

from niches.soccer.team_env import (LEAGUE_DEFAULT, MAX_FACTOR, MIN_FACTOR,
                                    allowed_factor, build_team_env,
                                    empty_store, generated_per_match,
                                    matches_recorded, record_match)


def _game(gid, home="Arsenal", away="Burnley"):
    return {"game_id": gid, "home_team": home, "away_team": away,
            "home_team_id": 359, "away_team_id": 379}


def _lines(home_stats, away_stats):
    """One player per side carrying that side's whole match total."""
    return [{"player": "H", "team_id": 359, **home_stats},
            {"player": "A", "team_id": 379, **away_stats}]


def _store_of(*matches):
    store = empty_store()
    for gid, home_stats, away_stats in matches:
        store = record_match(store, _game(gid), _lines(home_stats, away_stats))
    return store


# ------------------------------------------------------------- the cold start

def test_a_cold_store_builds_nothing_and_every_factor_stays_neutral():
    """Matchday 1: no matches played. The honest answer is 'no opinion'.

    The two lenses degrade DIFFERENTLY, and the difference is the whole of
    RULE 1. A missing multiplier degrades to 1.0, which literally means "no
    opinion" and leaves the projection built from the player's own rate. A
    missing per-match VOLUME has no such neutral value — any number we return
    is a specific claim about a specific club — so it degrades to None and the
    prop that needed it abstains."""
    assert build_team_env(empty_store()) == {}
    assert build_team_env(None) == {}
    for bad in (None, {}, {"clubs": "nonsense"}):
        assert allowed_factor(build_team_env(bad), "Arsenal", "sot") == 1.0
    assert generated_per_match({}, "Arsenal", "sot") is None


def test_an_unknown_club_is_never_invented():
    env = build_team_env(_store_of(("1", {"sot": 6}, {"sot": 2})))
    assert allowed_factor(env, "Real Madrid", "sot") == 1.0
    assert allowed_factor(env, None, "sot") == 1.0
    # No sample for this club → no volume. The league average is a shrink
    # target inside the table, never a stand-in for a club we've never seen.
    assert generated_per_match(env, "Real Madrid", "sot") is None


# ------------------------------------------------------------ the accumulator

def test_recording_is_idempotent_by_match_id():
    """A re-scan of yesterday's finals must not double-count them."""
    store = _store_of(("77", {"sot": 6}, {"sot": 2}))
    again = record_match(store, _game("77"), _lines({"sot": 6}, {"sot": 2}))
    assert matches_recorded(again) == 1
    assert again["clubs"] == store["clubs"]


def test_an_unreadable_box_teaches_nothing():
    for lines in ([], None,
                  [{"player": "H", "team_id": 359, "sot": 4}],   # one side
                  [{"player": "X", "team_id": 999, "sot": 4}]):  # unknown club
        assert record_match(empty_store(), _game("9"), lines) == empty_store()
    # A match record missing its team ids can't be joined to the box at all.
    assert record_match(empty_store(), {"game_id": "9", "home_team": "A"},
                        _lines({"sot": 4}, {"sot": 4})) == empty_store()


def test_the_two_sides_are_joined_by_id_not_by_order():
    """The home side's FOR is the away side's AGAINST — exactly, both ways."""
    store = _store_of(("1", {"sh": 20, "sot": 8, "goals": 3},
                            {"sh": 4, "sot": 1, "goals": 0}))
    clubs = store["clubs"]
    assert clubs["arsenal"]["for"]["sot"] == 8
    assert clubs["arsenal"]["against"]["sot"] == 1
    assert clubs["burnley"]["for"]["sot"] == 1
    assert clubs["burnley"]["against"]["sot"] == 8


# ----------------------------------------------------------------- the lenses

def test_a_generous_defence_reads_above_one_and_a_stingy_one_below():
    """Six matches each (past the trust floor) so the sample isn't shrunk to
    nothing: Burnley concede 8 SOT a game, Arsenal concede 1."""
    store = empty_store()
    for i in range(6):
        store = record_match(store, _game(str(i)),
                             _lines({"sot": 8}, {"sot": 1}))
    env = build_team_env(store)
    # An attacker facing Burnley (who allow 8 vs a 4.5 league average) is up…
    assert allowed_factor(env, "Burnley", "sot") > 1.0
    # …and facing Arsenal (who allow 1) is down.
    assert allowed_factor(env, "Arsenal", "sot") < 1.0


def test_the_factors_are_per_stat_never_one_blended_defence_number():
    """The WNBA lesson: a side can be generous with shots and stingy with
    goals. One number would smear the two together."""
    store = empty_store()
    for i in range(6):
        # Burnley let Arsenal shoot freely but concede almost nothing.
        store = record_match(store, _game(str(i)),
                             _lines({"sh": 22, "goals": 0},
                                    {"sh": 9, "goals": 1}))
    env = build_team_env(store)
    assert allowed_factor(env, "Burnley", "sh") > 1.0
    assert allowed_factor(env, "Burnley", "goals") < 1.0


def test_the_generated_lens_is_a_raw_rate_the_keeper_can_price():
    """The whole point of M1: a keeper facing a side that puts 8 on target is
    NOT the same prop as one facing a side that manages 1."""
    store = empty_store()
    for i in range(6):
        store = record_match(store, _game(str(i)),
                             _lines({"sot": 8}, {"sot": 1}))
    env = build_team_env(store)
    assert generated_per_match(env, "Arsenal", "sot") == \
        pytest.approx(8.0, abs=0.3)
    assert generated_per_match(env, "Burnley", "sot") == \
        pytest.approx(1.0, abs=0.3)
    # …and the old flat constant sits between them, which is why it was wrong.
    assert generated_per_match(env, "Burnley", "sot") < LEAGUE_DEFAULT["sot"] \
        < generated_per_match(env, "Arsenal", "sot")


# --------------------------------------------------------------- the guardrails

def test_a_thin_sample_is_shrunk_toward_the_league_not_believed():
    """One freak match must not hand a club a season-long verdict."""
    thin = build_team_env(_store_of(("1", {"sot": 12}, {"sot": 0})))
    fat = empty_store()
    for i in range(6):
        fat = record_match(fat, _game(str(i)), _lines({"sot": 12}, {"sot": 0}))
    fat = build_team_env(fat)
    thin_f = allowed_factor(thin, "Burnley", "sot")
    fat_f = allowed_factor(fat, "Burnley", "sot")
    assert 1.0 < thin_f < fat_f          # same story, weaker voice
    # The generated rate shrinks the same way.
    assert generated_per_match(thin, "Arsenal", "sot") \
        < generated_per_match(fat, "Arsenal", "sot")


def test_multipliers_are_clamped_however_extreme_the_record():
    """A nudge, never a takeover — even a side conceding 40 a game."""
    store = empty_store()
    for i in range(20):
        store = record_match(store, _game(str(i)),
                             _lines({"sot": 40}, {"sot": 0}))
    env = build_team_env(store)
    assert allowed_factor(env, "Burnley", "sot") == MAX_FACTOR
    assert allowed_factor(env, "Arsenal", "sot") == MIN_FACTOR


def test_a_missing_stat_is_a_gap_not_a_zero_verdict():
    """ESPN can omit a column. The club still gets a table for the stats it
    does have, and the missing one falls back to neutral rather than reading
    as 'this club allows nothing'."""
    store = _store_of(("1", {"sot": 6}, {"sot": 2}))    # no sh, no goals
    env = build_team_env(store)
    assert allowed_factor(env, "Burnley", "sot") > 1.0
    # Nobody generated any shots at all → the league average is the fallback,
    # so the ratio is 1.0 and the factor stays neutral.
    assert allowed_factor(env, "Burnley", "sh") == 1.0


def test_garbage_in_the_stored_table_degrades_to_neutral():
    """The table round-trips through system_state, so a malformed blob must
    read as 'no opinion' rather than take the scan down."""
    for junk in ({"arsenal": {"allowed": {"sot": "n/a"}}},
                 {"arsenal": {"allowed": None}},
                 {"arsenal": "not a dict"},
                 {"arsenal": {}}, "not a table", None):
        assert allowed_factor(junk, "Arsenal", "sot") == 1.0
        assert generated_per_match(junk, "Arsenal", "sot") is None


def test_the_store_survives_a_json_round_trip():
    """It lives in system_state, so it must be plain JSON — and rebuild to
    the same table after a restart."""
    import json
    store = _store_of(("1", {"sot": 6, "sh": 14, "goals": 2},
                            {"sot": 2, "sh": 7, "goals": 0}))
    revived = json.loads(json.dumps(store))
    assert build_team_env(revived) == build_team_env(store)
    assert matches_recorded(revived) == 1
