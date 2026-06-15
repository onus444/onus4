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


# --------------------------------------------------- real Kalshi ticker format
# Live KXMLBGAME tickers carry a 4-digit UTC start time between the date and the
# team codes (26JUN18 + 1410 + CLEMIL). These are the actual strings observed in
# the running discovery log.
def test_parse_match_winner_real_tickers():
    cases = [
        ("KXMLBGAME-26JUN181410CLEMIL-MIL", "MIL", "CLE", "MIL"),
        ("KXMLBGAME-26JUN181335TORBOS-TOR", "TOR", "TOR", "BOS"),
        ("KXMLBGAME-26JUN171540LAAAZ-LAA", "LAA", "LAA", "AZ"),
        ("KXMLBGAME-26JUN162005MINTEX-MIN", "MIN", "MIN", "TEX"),
        ("KXMLBGAME-26JUN151840MIAPHI-MIA", "MIA", "MIA", "PHI"),
    ]
    for ticker, subject, away, home in cases:
        result = parse_mlb_ticker(ticker)
        assert result is not None, f"failed to parse {ticker}"
        assert result["market_type"] == "match_winner", ticker
        assert result["subject_team"] == subject, ticker
        assert result["away_team"] == away, ticker
        assert result["home_team"] == home, ticker


def test_parse_captures_utc_time():
    result = parse_mlb_ticker("KXMLBGAME-26JUN181410CLEMIL-MIL")
    assert result["game_time_utc"] == "1410"
    assert result["game_date"] == "2026-06-18"


def test_parse_handles_two_and_three_letter_codes():
    # LAAAZ → LAA + AZ (3 + 2)
    result = parse_mlb_ticker("KXMLBGAME-26JUN171540LAAAZ-LAA")
    assert result["away_team"] == "LAA"
    assert result["home_team"] == "AZ"

    # SFATL → SF + ATL (2 + 3)
    result = parse_mlb_ticker("KXMLBGAME-26JUN171915SFATL-ATL")
    assert result["away_team"] == "SF"
    assert result["home_team"] == "ATL"


def test_total_runs_real_ticker_with_time():
    result = parse_mlb_ticker("KXMLBTOTALRUNS-26JUN181410CLEMIL-8.5")
    assert result["market_type"] == "total_runs"
    assert result["away_team"] == "CLE"
    assert result["home_team"] == "MIL"
    assert result["threshold"] == 8.5
    assert result["game_time_utc"] == "1410"


def test_parse_returns_unknown_on_malformed():
    cases = [
        "KXMLBGAME-malformed",
        "KXMLBGAME-26JUN18-MIL",
        "KXMLBGAME-26JUN181410XYZABC-MIL",  # XYZ/ABC are not real teams
    ]
    for ticker in cases:
        assert parse_mlb_ticker(ticker)["market_type"] == "unknown", ticker
