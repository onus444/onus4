"""Sprint 10 §B: each niche classifies its markets into the shared MarketType
vocabulary the prioritizer uses to prefer high-learning shapes."""

from config.global_config import GlobalConfig
from niches.base import MarketType
from niches.chess.niche import ChessNiche
from niches.cs2.niche import Cs2Niche
from venues.base import Market


def _market(market_id="M", series="", meta=None):
    return Market(market_id=market_id, venue="paper", title="t",
                  raw={"metadata": meta or {}, "series_ticker": series})


# ------------------------------------------------------------------- chess
def _chess():
    return ChessNiche(GlobalConfig())


def test_chess_titled_tuesday_is_large_field():
    n = _chess()
    assert n.classify_market_type(
        "KXTITLEDTUESDAY", _market(meta={})) == MarketType.LARGE_FIELD_WINNER


def test_chess_generic_winner_series_is_large_field():
    n = _chess()
    assert n.classify_market_type(
        "KXCHESS", _market(meta={})) == MarketType.LARGE_FIELD_WINNER


def test_chess_olympiad_is_large_field():
    n = _chess()
    assert n.classify_market_type(
        "KXCHESSOLYMPIAD", _market(meta={})) == MarketType.LARGE_FIELD_WINNER


def test_chess_world_championship_match_is_head_to_head():
    n = _chess()
    assert n.classify_market_type(
        "KXCHESSWORLDCHAMPION", _market(meta={})) == MarketType.HEAD_TO_HEAD


def test_chess_round_by_round_match_is_head_to_head():
    n = _chess()
    meta = {"market_type": "match_winner", "player_a": "Carlsen",
            "player_b": "Nakamura"}
    # Even inside a field tournament, a two-player match is head-to-head.
    assert n.classify_market_type(
        "KXGCT", _market(meta=meta)) == MarketType.HEAD_TO_HEAD


def test_chess_tournament_winner_metadata_is_large_field():
    n = _chess()
    meta = {"market_type": "tournament_winner", "player_a": "Carlsen"}
    assert n.classify_market_type(
        "KXGCT", _market(meta=meta)) == MarketType.LARGE_FIELD_WINNER


def test_chess_rating_threshold_is_yes_no_event():
    n = _chess()
    assert n.classify_market_type(
        "KXFIDERATING", _market(meta={})) == MarketType.YES_NO_EVENT


# -------------------------------------------------------------------- cs2
def _cs2():
    return Cs2Niche(GlobalConfig())


def test_cs2_game_is_head_to_head():
    n = _cs2()
    assert n.classify_market_type(
        "KXCS2GAME", _market(meta={})) == MarketType.HEAD_TO_HEAD


def test_cs2_map_series_is_declined():
    n = _cs2()
    assert n.classify_market_type(
        "KXCS2MAP", _market(meta={})) == MarketType.DECLINED


def test_cs2_map_market_id_prefix_is_declined():
    n = _cs2()
    # Even mislabeled (no match_type), a KXCS2MAP* ticker is declined.
    assert n.classify_market_type(
        "", _market(market_id="KXCS2MAP-25-X", meta={})) == MarketType.DECLINED


def test_cs2_map_winner_metadata_is_declined():
    n = _cs2()
    assert n.classify_market_type(
        "KXCS2", _market(meta={"match_type": "map_winner"})) == MarketType.DECLINED


def test_cs2_total_maps_is_over_under():
    n = _cs2()
    assert n.classify_market_type(
        "KXCS2TOTALMAPS", _market(meta={})) == MarketType.OVER_UNDER
    assert n.classify_market_type(
        "KXCS2", _market(meta={"match_type": "total_maps"})) \
        == MarketType.OVER_UNDER


def test_cs2_qualifiers_is_head_to_head():
    n = _cs2()
    assert n.classify_market_type(
        "KXCS2QUALIFIERS", _market(meta={})) == MarketType.HEAD_TO_HEAD


def test_cs2_tournament_winner_field_size():
    n = _cs2()
    big = n.classify_market_type("KXCS2", _market(meta={"field_size": 16}))
    small = n.classify_market_type("KXCS2", _market(meta={"field_size": 4}))
    assert big == MarketType.LARGE_FIELD_WINNER
    assert small == MarketType.SMALL_FIELD_WINNER
