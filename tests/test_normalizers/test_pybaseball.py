"""pybaseball normalizer: advanced pitcher stats → PlayerStats (FIP in extras);
park factors pass through as a plain lookup dict."""

from data_normalization.normalizers.pybaseball import PyBaseballNormalizer


class _FakePyb:
    def __init__(self, advanced=None, parks=None):
        self._adv = advanced
        self._parks = parks or {}

    def get_pitcher_advanced(self, name, season=None):
        return self._adv

    def get_park_factors(self, season=None):
        return self._parks


def test_disabled_when_source_missing():
    ps = PyBaseballNormalizer(None).get_pitcher_advanced("Blake Snell")
    assert ps.meta.is_empty and ps.meta.empty_reason == "disabled"
    assert PyBaseballNormalizer(None).get_park_factors() == {}


def test_entity_not_found_when_no_name():
    ps = PyBaseballNormalizer(_FakePyb()).get_pitcher_advanced("")
    assert ps.meta.is_empty and ps.meta.empty_reason == "entity_not_found"


def test_pitcher_advanced_populated():
    src = _FakePyb(advanced={"player_name": "Blake Snell", "FIP": 2.71,
                             "ERA": 3.42, "season": 2026})
    ps = PyBaseballNormalizer(src).get_pitcher_advanced("Blake Snell", 2026)
    assert not ps.meta.is_empty
    assert ps.extras["FIP"] == 2.71 and ps.extras["ERA"] == 3.42
    assert ps.player_name == "Blake Snell"


def test_park_factors_passthrough():
    src = _FakePyb(parks={"COL": 115.0})
    assert PyBaseballNormalizer(src).get_park_factors()["COL"] == 115.0
