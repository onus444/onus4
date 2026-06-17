"""Kalshi odds normalizer: a market record → canonical MarketOdds; an unknown id
is entity_not_found; a missing source is disabled."""

import types

from data_normalization.normalizers.kalshi_odds import KalshiOddsNormalizer


class _FakeKalshi:
    def __init__(self, markets):
        self._markets = markets

    def get_markets(self, series=""):
        return self._markets


def _mkt(mid, yb=0.4, ya=0.45, vol=100):
    return types.SimpleNamespace(market_id=mid, yes_bid=yb, yes_ask=ya,
                                 volume=vol)


def test_disabled_when_source_missing():
    odds = KalshiOddsNormalizer(None).get_market_odds("KX-1")
    assert odds.meta.is_empty and odds.meta.empty_reason == "disabled"


def test_entity_not_found():
    odds = KalshiOddsNormalizer(_FakeKalshi([_mkt("KX-2")])).get_market_odds(
        "KX-1")
    assert odds.meta.is_empty and odds.meta.empty_reason == "entity_not_found"


def test_populated():
    odds = KalshiOddsNormalizer(_FakeKalshi([_mkt("KX-1", 0.4, 0.45, 250)])
                                ).get_market_odds("KX-1")
    assert not odds.meta.is_empty
    assert odds.yes_bid == 0.4 and odds.yes_ask == 0.45 and odds.volume == 250
