"""Polymarket odds normalizer: a market record → canonical MarketOdds; defensive
about misses (unknown id / source error / disabled)."""

from data_normalization.normalizers.polymarket_odds import \
    PolymarketOddsNormalizer


class _FakePoly:
    def __init__(self, records, raises=False):
        self._records = records
        self._raises = raises

    def get(self, query):
        if self._raises:
            raise RuntimeError("boom")
        return self._records


def test_disabled_when_source_missing():
    odds = PolymarketOddsNormalizer(None).get_market_odds("M-1")
    assert odds.meta.is_empty and odds.meta.empty_reason == "disabled"


def test_source_unavailable():
    odds = PolymarketOddsNormalizer(_FakePoly([], raises=True)).get_market_odds(
        "M-1")
    assert odds.meta.is_empty and odds.meta.empty_reason == "source_unavailable"


def test_entity_not_found():
    odds = PolymarketOddsNormalizer(_FakePoly([{"market_id": "M-2"}])
                                    ).get_market_odds("M-1")
    assert odds.meta.is_empty and odds.meta.empty_reason == "entity_not_found"


def test_populated():
    rec = {"market_id": "M-1", "yes_bid": 0.6, "yes_ask": 0.63,
           "no_bid": 0.37, "no_ask": 0.4, "volume": 500}
    odds = PolymarketOddsNormalizer(_FakePoly([rec])).get_market_odds("M-1")
    assert not odds.meta.is_empty
    assert odds.yes_bid == 0.6 and odds.no_ask == 0.4 and odds.volume == 500
