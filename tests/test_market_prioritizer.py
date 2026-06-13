"""MarketPrioritizer: scoring is monotonic in volume, liquidity, and
time-to-close, and ranking puts the best markets first."""

import time

import pytest

from discovery.market_discovery import DiscoveredMarket
from discovery.market_prioritizer import MarketPrioritizer


def _dm(market_id="M", volume=1000, yes_bid=0.48, yes_ask=0.52,
        hours_to_close=72.0, player_a="Carlsen", player_b="Firouzja",
        niche="chess"):
    closes = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                           time.gmtime(time.time() + hours_to_close * 3600))
    meta = ({"player_a": player_a, "player_b": player_b} if niche == "chess"
            else {"team_a": player_a, "team_b": player_b})
    return DiscoveredMarket(
        market_id=market_id, event_ticker="E", series_ticker="S",
        title=f"{player_a} vs {player_b}", niche=niche, closes_at=closes,
        yes_bid=yes_bid, yes_ask=yes_ask, volume=volume, metadata=meta)


@pytest.fixture
def prioritizer():
    return MarketPrioritizer(config=None, memory=None)


def _score(prioritizer, dm, now):
    return prioritizer.prioritize([dm], "chess", now=now)[0].score


# ----------------------------------------------------------- monotonicity
def test_score_monotonic_in_volume(prioritizer):
    now = time.time()
    low = _score(prioritizer, _dm(volume=100), now)
    mid = _score(prioritizer, _dm(volume=5_000), now)
    high = _score(prioritizer, _dm(volume=80_000), now)
    assert low < mid < high


def test_score_monotonic_in_liquidity(prioritizer):
    now = time.time()
    wide = _score(prioritizer, _dm(yes_bid=0.40, yes_ask=0.60), now)   # 0.20 spread
    mid = _score(prioritizer, _dm(yes_bid=0.45, yes_ask=0.55), now)    # 0.10 spread
    tight = _score(prioritizer, _dm(yes_bid=0.49, yes_ask=0.51), now)  # 0.02 spread
    assert wide < mid < tight


def test_score_monotonic_in_time_to_close(prioritizer):
    now = time.time()
    # Sprint 6 band curve peaks in the 3-14 day window and decays further out.
    far = _score(prioritizer, _dm(hours_to_close=24 * 60), now)   # 60 days → 0.4
    mid = _score(prioritizer, _dm(hours_to_close=24 * 20), now)   # 20 days → 0.7
    ideal = _score(prioritizer, _dm(hours_to_close=24 * 5), now)  # 5 days  → 1.0
    assert far < mid < ideal


def test_no_quotes_scores_lower_than_tight_book(prioritizer):
    now = time.time()
    no_book = _score(prioritizer, _dm(yes_bid=None, yes_ask=None), now)
    booked = _score(prioritizer, _dm(yes_bid=0.49, yes_ask=0.51), now)
    assert no_book < booked


def test_data_richness_rewards_both_subjects(prioritizer):
    now = time.time()
    both = _score(prioritizer, _dm(player_a="Carlsen", player_b="Firouzja"), now)
    one = _score(prioritizer, _dm(player_a="Carlsen", player_b=None), now)
    assert both > one


# --------------------------------------------------------------- ranking
def test_prioritize_ranks_and_numbers(prioritizer):
    now = time.time()
    markets = [
        _dm("thin", volume=50, yes_bid=0.30, yes_ask=0.70, hours_to_close=24 * 90),
        _dm("strong", volume=90_000, yes_bid=0.49, yes_ask=0.51,
            hours_to_close=24 * 3),
        _dm("mid", volume=3_000, yes_bid=0.45, yes_ask=0.55, hours_to_close=24 * 5),
    ]
    ranked = prioritizer.prioritize(markets, "chess", now=now)
    assert [pm.rank for pm in ranked] == [1, 2, 3]
    assert ranked[0].market.market_id == "strong"
    assert ranked[-1].market.market_id == "thin"
    # Scores strictly descending with rank.
    assert ranked[0].score >= ranked[1].score >= ranked[2].score
    assert ranked[0].reasoning   # one-line human reason present
