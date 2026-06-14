"""Sprint 10 §B: the prioritizer prefers high-learning market shapes via a
per-type multiplier, and filters DECLINED markets out entirely."""

import time

from config.global_config import GlobalConfig
from discovery.market_discovery import DiscoveredMarket
from discovery.market_prioritizer import MarketPrioritizer
from niches.cs2.niche import Cs2Niche


def _dm(market_id, series, meta, niche="cs2", hours=72.0):
    closes = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                           time.gmtime(time.time() + hours * 3600))
    return DiscoveredMarket(
        market_id=market_id, event_ticker="E", series_ticker=series,
        title=market_id, niche=niche, closes_at=closes,
        yes_bid=0.48, yes_ask=0.52, volume=1000, metadata=meta)


def test_head_to_head_outranks_large_field_with_same_base():
    """A head-to-head with identical base inputs beats a large-field winner
    purely on the type multiplier (1.5 vs 0.4)."""
    cfg = GlobalConfig()
    niche = Cs2Niche(cfg)
    h2h = _dm("KXCS2GAME-1", "KXCS2GAME",
              {"match_type": "match_winner", "team_a": "NaVi", "team_b": "G2"})
    field = _dm("KXCS2-1", "KXCS2",
                {"match_type": "tournament_winner", "team_a": "NaVi",
                 "field_size": 16})
    ranked = MarketPrioritizer(cfg).prioritize([field, h2h], niche)
    assert ranked[0].market.market_id == "KXCS2GAME-1"
    assert ranked[0].score > ranked[1].score
    assert "head_to_head" in ranked[0].reasoning


def test_declined_markets_filtered_entirely():
    """KXCS2MAP markets never appear in the prioritized output — no score, no
    rank, no priority row. They stop consuming the niche's cycle budget."""
    cfg = GlobalConfig()
    niche = Cs2Niche(cfg)
    game = _dm("KXCS2GAME-1", "KXCS2GAME",
               {"match_type": "match_winner", "team_a": "NaVi", "team_b": "G2"})
    maps = [_dm(f"KXCS2MAP-{i}", "KXCS2MAP",
                {"match_type": "map_winner", "team_a": "NaVi", "team_b": "G2",
                 "map_number": i}) for i in range(5)]
    ranked = MarketPrioritizer(cfg).prioritize([game, *maps], niche)
    ids = {pm.market.market_id for pm in ranked}
    assert ids == {"KXCS2GAME-1"}
    assert all(not pm.market.market_id.startswith("KXCS2MAP") for pm in ranked)


def test_over_under_outranks_large_field():
    cfg = GlobalConfig()
    niche = Cs2Niche(cfg)
    ou = _dm("KXCS2TOTALMAPS-1", "KXCS2TOTALMAPS",
             {"match_type": "total_maps", "team_a": "NaVi", "team_b": "G2"})
    field = _dm("KXCS2-1", "KXCS2",
                {"match_type": "tournament_winner", "team_a": "NaVi"})
    ranked = MarketPrioritizer(cfg).prioritize([field, ou], niche)
    assert ranked[0].market.market_id == "KXCS2TOTALMAPS-1"


def test_string_niche_degrades_to_neutral_multiplier():
    """A string-niche caller (no classifier) keeps the legacy behavior: scores
    are unaffected and nothing is filtered."""
    cfg = GlobalConfig()
    m = _dm("M", "KXCS2MAP", {"match_type": "map_winner"}, niche="cs2")
    ranked = MarketPrioritizer(cfg).prioritize([m], "cs2")
    assert len(ranked) == 1  # not filtered — string niche has no classifier
    assert "type" not in ranked[0].reasoning
