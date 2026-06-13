"""Sprint 6: the prioritizer scores research-ability, not current liquidity.

The critical bug fix — Kalshi markets show $0 volume / no quotes until close to
event time, but a market we can research (subjects covered, closing in 1-14
days) deserves a prediction anyway. The edge engine still won't *bet* without a
book; that's a separate, downstream gate.
"""

import time

from discovery.market_discovery import DiscoveredMarket
from discovery.market_prioritizer import MarketPrioritizer


def _dm(volume=0, yes_bid=None, yes_ask=None, hours=24 * 4,
        team_a="NaVi", team_b="G2"):
    closes = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                           time.gmtime(time.time() + hours * 3600))
    meta = {}
    if team_a:
        meta["team_a"] = team_a
    if team_b:
        meta["team_b"] = team_b
    return DiscoveredMarket(
        market_id="M", event_ticker="E", series_ticker="KXCS2", title="m",
        niche="cs2", closes_at=closes, yes_bid=yes_bid, yes_ask=yes_ask,
        volume=volume, metadata=meta)


def test_full_data_no_quotes_clears_threshold():
    # Both subjects covered, $0 volume, no quotes, 4 days out → easily > 0.30.
    p = MarketPrioritizer()
    dm = _dm(volume=0, yes_bid=None, yes_ask=None, hours=24 * 4)
    score = p.prioritize([dm], "cs2")[0].score
    assert score > 0.30


def test_weak_data_far_dated_below_threshold():
    # No resolvable subjects, no quotes, 60 days out → far below 0.30.
    p = MarketPrioritizer()
    dm = _dm(volume=0, yes_bid=None, yes_ask=None, hours=24 * 60,
             team_a=None, team_b=None)
    score = p.prioritize([dm], "cs2")[0].score
    assert score < 0.30


def test_no_quotes_does_not_zero_a_researchable_market():
    # A no-quote market scores below an otherwise-identical quoted one, but is
    # still well above the threshold — it isn't gated out.
    p = MarketPrioritizer()
    no_book = p.prioritize([_dm(yes_bid=None, yes_ask=None)], "cs2")[0].score
    booked = p.prioritize([_dm(yes_bid=0.49, yes_ask=0.51)], "cs2")[0].score
    assert no_book < booked
    assert no_book > 0.30


class _FakeNiche:
    """A niche object exposing its own data-coverage check — what the
    orchestrator actually passes in (Addendum D: coverage lives in the niche)."""
    name = "cs2"

    def __init__(self, richness):
        self._r = richness

    def data_richness_for(self, market):
        return self._r


def test_uses_niche_data_richness_when_niche_object_passed():
    p = MarketPrioritizer()
    dm = _dm(hours=24 * 4)
    high = p.prioritize([dm], _FakeNiche(1.0))[0].score
    low = p.prioritize([dm], _FakeNiche(0.1))[0].score
    assert high > low
