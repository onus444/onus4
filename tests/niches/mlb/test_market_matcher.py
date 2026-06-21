"""The bonus venue layer: pair venue-agnostic theses with the Kalshi markets a
game actually lists, by player + prop type, preferring the matching line."""

from niches.mlb.market_matcher import match_markets
from niches.mlb.thesis import Thesis


def _thesis(player, market_type, line, side="YES"):
    return Thesis(game_pk=1, player=player, player_id=None,
                  market_type=market_type, line=line, threshold_mode="over",
                  side=side, headline="x", model_prob=0.7, baseline=0.45,
                  edge=0.25, conviction=0.2, confidence=0.8,
                  opposing_pitcher=None, reasons=[])


def test_matches_by_player_and_type_preserving_order():
    theses = [_thesis("Gerrit Cole", "player_strikeouts", 5.5),
              _thesis("Aaron Judge", "player_home_run", 1)]
    refs = [{"market_id": "KXSO-COLE", "player": "Gerrit Cole",
             "market_type": "player_strikeouts", "line": 5.5,
             "kalshi_url": "http://k/so"}]
    matched = match_markets(theses, refs)
    assert [m.thesis.player for m in matched] == ["Gerrit Cole", "Aaron Judge"]
    assert matched[0].has_market and matched[0].market.same_line
    assert matched[0].market.kalshi_url == "http://k/so"
    # No Kalshi market for Judge's HR prop — thesis still stands, venue absent.
    assert matched[1].market is None


def test_prefers_closest_line_and_flags_near_match():
    theses = [_thesis("Gerrit Cole", "player_strikeouts", 5.5)]
    refs = [{"market_id": "K-65", "player": "Gerrit Cole",
             "market_type": "player_strikeouts", "line": 6.5, "kalshi_url": "u65"},
            {"market_id": "K-55", "player": "Gerrit Cole",
             "market_type": "player_strikeouts", "line": 5.5, "kalshi_url": "u55"}]
    m = match_markets(theses, refs)[0].market
    assert m.market_id == "K-55" and m.same_line is True

    # Only a different line available → still matches, flagged as not same_line.
    m2 = match_markets(theses, [refs[0]])[0].market
    assert m2.market_id == "K-65" and m2.same_line is False


def test_name_folding_matches_accents_and_suffixes():
    theses = [_thesis("José Ramírez", "player_total_bases", 1.5)]
    refs = [{"market_id": "K", "player": "Jose Ramirez",
             "market_type": "player_total_bases", "line": 1.5, "kalshi_url": "u"}]
    assert match_markets(theses, refs)[0].has_market


def test_no_refs_yields_all_unmatched():
    theses = [_thesis("A", "player_hits", 0.5)]
    assert match_markets(theses, [])[0].market is None
