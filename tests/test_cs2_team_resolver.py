"""S4 fix: CS2 team-alias resolver — curated map, feed match, and a clean None
for genuinely unknown teams (uninformed prior beats wrong data)."""

from niches.cs2.team_resolver import CS2TeamResolver


def test_curated_alias_resolves():
    r = CS2TeamResolver()
    res = r.resolve("TDK")
    assert res is not None
    assert res["canonical_name"] == "tropa do kingui"
    assert res["source"] == "alias_map"


def test_ex_coalesce_alias_resolves():
    r = CS2TeamResolver()
    assert r.resolve("ex-coalesce")["canonical_name"] == "ex-coalesce"
    assert r.resolve("Coalesce")["canonical_name"] == "ex-coalesce"


def test_alias_is_case_insensitive():
    r = CS2TeamResolver()
    assert r.resolve("NaVi")["canonical_name"] == "natus vincere"


def test_feed_exact_match():
    r = CS2TeamResolver(known_teams={"the mongolz", "some new org"})
    res = r.resolve("some new org")
    assert res["source"] == "feed_exact"
    assert res["canonical_name"] == "some new org"


def test_feed_fuzzy_match_on_shared_token():
    r = CS2TeamResolver(known_teams={"team falcons"})
    res = r.resolve("Falcons")
    assert res is not None
    assert res["canonical_name"] == "team falcons"
    assert res["source"] == "feed_fuzzy"


def test_unknown_team_returns_none():
    r = CS2TeamResolver(known_teams={"natus vincere"})
    assert r.resolve("Totally Unknown Org 9000") is None


def test_empty_input_returns_none():
    r = CS2TeamResolver()
    assert r.resolve("") is None
    assert r.resolve("   ") is None
