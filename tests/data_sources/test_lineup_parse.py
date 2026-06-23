"""Lineup parse: pitchers are never batters (universal DH), so the batter prop
models aren't handed non-hitters that abstain noisily."""

from data_sources.mlb_stats_api import _parse_lineup_payload


def _box(batters, players):
    return {"home": {"batters": batters, "players": players, "pitchers": [99]},
            "away": {"batters": [], "players": {}}}


def test_pitchers_dropped_from_batting_order():
    raw = _box(
        batters=[1, 99, 2],
        players={
            "ID1": {"person": {"fullName": "Real Hitter"},
                    "position": {"abbreviation": "SS"}},
            "ID99": {"person": {"fullName": "Sandy Alcantara"},
                     "position": {"abbreviation": "P"}},
            "ID2": {"person": {"fullName": "Another Hitter"},
                    "position": {"abbreviation": "CF"}},
        })
    parsed = _parse_lineup_payload(raw)
    names = [b["name"] for b in parsed["home"]["batting_order"]]
    assert names == ["Real Hitter", "Another Hitter"]
    assert "Sandy Alcantara" not in names
    # Position is carried through for any downstream use.
    assert parsed["home"]["batting_order"][0]["position"] == "SS"
