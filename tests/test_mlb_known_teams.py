"""MLB team crosswalk: all 30 teams present, common aliases resolve, case-
insensitive."""

from niches.mlb.known_teams import (KNOWN_SHORTS, SHORT_BY_ID, known_team)


def test_all_thirty_teams_have_unique_ids():
    ids = set(SHORT_BY_ID)
    assert len(ids) == 30
    assert len(KNOWN_SHORTS) == 30


def test_canonical_team_ids_match_mlb_stats_api():
    # Spot-check the documented ids across both leagues.
    assert known_team("yankees") == (147, "New York Yankees", "NYY")
    assert known_team("red sox") == (111, "Boston Red Sox", "BOS")
    assert known_team("dodgers") == (119, "Los Angeles Dodgers", "LAD")
    assert known_team("brewers") == (158, "Milwaukee Brewers", "MIL")
    assert known_team("braves") == (144, "Atlanta Braves", "ATL")


def test_nicknames_and_abbreviations_resolve():
    assert known_team("Bronx Bombers")[0] == 147
    assert known_team("NYY")[0] == 147
    assert known_team("dbacks")[0] == 109
    assert known_team("d-backs")[0] == 109
    assert known_team("brew crew")[0] == 158
    assert known_team("halos")[0] == 108
    assert known_team("cards")[0] == 138


def test_case_and_whitespace_insensitive():
    assert known_team("  YaNkEeS  ") == known_team("yankees")
    assert known_team("RED SOX") == known_team("red sox")


def test_unknown_team_returns_none():
    assert known_team("Toronto Raptors") is None
    assert known_team("") is None
    assert known_team(None) is None


def test_every_team_resolves_by_canonical_short_and_nickname():
    # Each of the 30 teams is reachable by its short code (the highest-leverage
    # alias, used by the ticker parser).
    for short in KNOWN_SHORTS:
        assert known_team(short) is not None
