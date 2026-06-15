"""Kalshi MLB ticker parsing across the known series formats."""

from niches.mlb.ticker_parser import parse_mlb_ticker


def test_game_ticker():
    m = parse_mlb_ticker("KXMLBGAME-26JUN15LADNYM-LAD")
    assert m["market_type"] == "match_winner"
    assert m["subject_team"] == "LAD"
    assert m["opponent_team"] == "NYM"
    assert m["away_team"] == "LAD"
    assert m["home_team"] == "NYM"
    assert m["is_home"] is False
    assert m["game_date"] == "2026-06-15"
    assert m["series"] == "KXMLBGAME"


def test_game_ticker_home_subject():
    m = parse_mlb_ticker("KXMLBGAME-26JUN15LADNYM-NYM")
    assert m["subject_team"] == "NYM"
    assert m["opponent_team"] == "LAD"
    assert m["is_home"] is True


def test_two_letter_short_codes_split_correctly():
    # KC and SD are 2-letter codes — the splitter must still find both halves.
    m = parse_mlb_ticker("KXMLBGAME-26JUL04KCSD-SD")
    assert m["away_team"] == "KC"
    assert m["home_team"] == "SD"
    assert m["subject_team"] == "SD"
    assert m["is_home"] is True


def test_series_ticker():
    m = parse_mlb_ticker("KXMLBSERIES-26JUN15LADNYM-NYM")
    assert m["market_type"] == "series_winner"
    assert m["subject_team"] == "NYM"
    assert m["opponent_team"] == "LAD"


def test_total_runs_ticker():
    m = parse_mlb_ticker("KXMLBTOTALRUNS-26JUN15LADNYM-8.5")
    assert m["market_type"] == "total_runs"
    assert m["threshold"] == 8.5
    assert m["home_team"] == "NYM"
    assert m["away_team"] == "LAD"
    assert m["game_date"] == "2026-06-15"


def test_world_series_ticker():
    m = parse_mlb_ticker("KXMLBWORLDSERIES-NYY")
    assert m["market_type"] == "world_series"
    assert m["subject_team"] == "NYY"
    assert m["subject_team_id"] == 147


def test_playoff_ticker():
    m = parse_mlb_ticker("KXMLBPLAYOFF-26OCT05LADNYM-LAD")
    assert m["market_type"] == "playoff"
    assert m["subject_team"] == "LAD"
    assert m["game_date"] == "2026-10-05"


def test_malformed_ticker_returns_unknown_not_raises():
    m = parse_mlb_ticker("KXMLBGAME-garbage")
    assert m["market_type"] == "unknown"
    assert "parse_error" in m


def test_unknown_series_prefix():
    m = parse_mlb_ticker("KXNFLGAME-26JUN15LADNYM-LAD")
    assert m["market_type"] == "unknown"


def test_empty_ticker():
    assert parse_mlb_ticker("")["market_type"] == "unknown"
