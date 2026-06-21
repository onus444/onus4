"""kalshi_market_url builds the right external link from ticker parts.

This is the single place the Kalshi URL scheme is encoded (dashboard-only UI
convenience). If Kalshi changes the scheme, only the helper — and these tests —
change.
"""

from __future__ import annotations

from dashboard.formatting import kalshi_market_url


def test_titled_tuesday_format():
    url = kalshi_market_url(
        "KXTITLEDTUESDAY-26JUN16-WSO",
        series_ticker="KXTITLEDTUESDAY",
        event_ticker="KXTITLEDTUESDAY-26JUN16")
    assert url == ("https://kalshi.com/markets/"
                   "kxtitledtuesday/kxtitledtuesday-26jun16")


def test_cs2_map_winner_format():
    url = kalshi_market_url(
        "KXCS2MAP-26JUN140400CLUWRA-2-CLU",
        series_ticker="KXCS2MAP",
        event_ticker="KXCS2MAP-26JUN140400CLUWRA-2")
    assert url == ("https://kalshi.com/markets/"
                   "kxcs2map/kxcs2map-26jun140400cluwra-2")


def test_series_ticker_derived_when_missing():
    # The series is the leading dash-segment, so it can be derived from the
    # market id when not supplied (the Discord path often has only the ticker).
    expected = ("https://kalshi.com/markets/"
                "kxtitledtuesday/kxtitledtuesday-26jun16")
    assert kalshi_market_url("KXTITLEDTUESDAY-26JUN16-WSO",
                             series_ticker=None) == expected
    assert kalshi_market_url("KXTITLEDTUESDAY-26JUN16-WSO",
                             series_ticker="") == expected


def test_lowercases_inputs():
    url = kalshi_market_url("M-1", series_ticker="UPPER",
                            event_ticker="UPPER-EVT")
    assert url == "https://kalshi.com/markets/upper/upper-evt"


def test_derives_event_ticker_from_market_id():
    # Only market_id + series_ticker given: strip the trailing subject suffix.
    url = kalshi_market_url("KXTITLEDTUESDAY-26JUN16-WSO",
                            series_ticker="KXTITLEDTUESDAY")
    assert url == ("https://kalshi.com/markets/"
                   "kxtitledtuesday/kxtitledtuesday-26jun16")


def test_unparseable_market_id_returns_none_when_no_event_ticker():
    # No dash to split on and no explicit event_ticker → can't build confidently.
    assert kalshi_market_url("NODASH", series_ticker="SERIES") is None
    assert kalshi_market_url(None, series_ticker="SERIES") is None
