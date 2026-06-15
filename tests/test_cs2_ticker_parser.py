"""S2 fix: CS2 ticker → structured metadata parser.

Covers the three CS2 ticker shapes, subject/opponent extraction from the
concatenated team codes, and None for malformed tickers.
"""

from niches.cs2.ticker_parser import parse_cs2_ticker


def test_parses_match_winner_ticker():
    parsed = parse_cs2_ticker("KXCS2GAME-26JUN150430DXARSTR-DXA")
    assert parsed is not None
    assert parsed["market_type"] == "match_winner"
    assert parsed["subject"] == "DXA"
    assert parsed["opponent"] == "RSTR"
    assert parsed["date_code"] == "26JUN150430"
    assert parsed["raw_teams"] == "DXARSTR"
    assert "DXA" in parsed["title"] and "RSTR" in parsed["title"]


def test_parses_map_winner_ticker():
    parsed = parse_cs2_ticker("KXCS2MAP-26JUN150430DXARSTR-2-DXA")
    assert parsed is not None
    assert parsed["market_type"] == "map_winner"
    assert parsed["subject"] == "DXA"
    assert parsed["opponent"] == "RSTR"
    assert parsed["map_number"] == 2
    assert "map 2" in parsed["title"]


def test_parses_total_maps_ticker():
    parsed = parse_cs2_ticker("KXCS2TOTALMAPS-26JUN150430DXARSTR-2")
    assert parsed is not None
    assert parsed["market_type"] == "total_maps"
    assert parsed["threshold"] == "2"
    assert parsed["raw_teams"] == "DXARSTR"
    assert "2 maps" in parsed["title"]


def test_subject_not_prefix_of_teams_leaves_opponent_none():
    # Subject that isn't a substring of the concatenated teams → opponent None,
    # but the market is still parsed (subject + type populated).
    parsed = parse_cs2_ticker("KXCS2GAME-26JUN150430DXARSTR-ZZZ")
    assert parsed is not None
    assert parsed["subject"] == "ZZZ"
    assert parsed["opponent"] is None


def test_case_insensitive():
    assert parse_cs2_ticker("kxcs2game-26JUN150430dxarstr-dxa") is not None


def test_malformed_tickers_return_none():
    for bad in ("", "FOO", "KXCS2GAME-nope", "KXCHESSTT-25JUN17-CARLSEN",
                "KXCS2GAME-26JUN150430DXARSTR"):  # no subject suffix
        assert parse_cs2_ticker(bad) is None
