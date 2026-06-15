"""Regression net for the real Kalshi KXMLBGAME format.

Sprint 13 shipped a regex that omitted the 4-digit UTC start time Kalshi puts
between the date and the team codes, so every live ticker fell through to
``market_type='unknown'`` (82 markets discovered, 0 actionable). These fixtures
are drawn from the running discovery log and cover every team short code Kalshi
uses — they must all classify as ``match_winner`` and split into the correct
away/home pair.
"""

from niches.mlb.ticker_parser import parse_mlb_ticker

# (ticker, expected_away, expected_home). One per pairing covering all 30 codes,
# plus both-subject variants of the five literal tickers seen in the log.
OBSERVED = [
    ("KXMLBGAME-26JUN181410CLEMIL-MIL", "CLE", "MIL"),
    ("KXMLBGAME-26JUN181410CLEMIL-CLE", "CLE", "MIL"),
    ("KXMLBGAME-26JUN181335TORBOS-TOR", "TOR", "BOS"),
    ("KXMLBGAME-26JUN181335TORBOS-BOS", "TOR", "BOS"),
    ("KXMLBGAME-26JUN171540LAAAZ-LAA", "LAA", "AZ"),
    ("KXMLBGAME-26JUN171540LAAAZ-AZ", "LAA", "AZ"),
    ("KXMLBGAME-26JUN162005MINTEX-MIN", "MIN", "TEX"),
    ("KXMLBGAME-26JUN162005MINTEX-TEX", "MIN", "TEX"),
    ("KXMLBGAME-26JUN151840MIAPHI-MIA", "MIA", "PHI"),
    ("KXMLBGAME-26JUN151840MIAPHI-PHI", "MIA", "PHI"),
    ("KXMLBGAME-26JUN181810PITATH-PIT", "PIT", "ATH"),
    ("KXMLBGAME-26JUN181710BALSEA-SEA", "BAL", "SEA"),
    ("KXMLBGAME-26JUN182010COLCHC-CHC", "COL", "CHC"),
    ("KXMLBGAME-26JUN181915CWSNYY-NYY", "CWS", "NYY"),
    ("KXMLBGAME-26JUN171915SFATL-ATL", "SF", "ATL"),
    ("KXMLBGAME-26JUN180005TBLAD-LAD", "TB", "LAD"),
    ("KXMLBGAME-26JUN182040DETHOU-HOU", "DET", "HOU"),
    ("KXMLBGAME-26JUN181840SDSTL-STL", "SD", "STL"),
    ("KXMLBGAME-26JUN181810KCWSH-WSH", "KC", "WSH"),
    ("KXMLBGAME-26JUN181840NYMCIN-CIN", "NYM", "CIN"),
]


def test_parses_all_observed_kalshi_tickers():
    """Every ticker from the running log should classify as match_winner."""
    failures = [t for t, *_ in OBSERVED
                if parse_mlb_ticker(t)["market_type"] != "match_winner"]
    assert not failures, f"failed to parse: {failures[:5]}"


def test_team_split_is_correct_for_every_observed_ticker():
    for ticker, away, home in OBSERVED:
        result = parse_mlb_ticker(ticker)
        assert result["away_team"] == away, ticker
        assert result["home_team"] == home, ticker


def test_every_observed_ticker_has_utc_time_and_iso_date():
    for ticker, *_ in OBSERVED:
        result = parse_mlb_ticker(ticker)
        assert result["game_time_utc"] and len(result["game_time_utc"]) == 4
        assert result["game_date"].startswith("2026-06-")
