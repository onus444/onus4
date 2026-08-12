"""A refused upstream feed must never be published as an empty slate.

ESPN's edge 403s a custom User-Agent (verified live: our identifying agent AND a
spoofed "Mozilla/5.0" both got 403; requests' own default got the full slate).
That 403 was swallowed into ``[]``, which the board then showed as "no games
today" while the games plainly existed. These tests pin both halves of the fix:
the agent that gets served, and the failure that must stay visible.
"""

from data_sources.base import DataSource
from data_sources.espn_api import ESPNSource
from niches.basketball.espn_data import BasketballData
from niches.basketball.league import WNBA


class _Boom:
    """A source whose scoreboard fetch is refused, exactly as ESPN's 403 was."""

    def get(self, query):
        raise RuntimeError("403 Client Error: Forbidden")


class _Fine:
    def __init__(self, rows):
        self._rows = rows

    def get(self, query):
        return self._rows


def test_espn_source_sends_no_custom_user_agent():
    """ESPN refuses a custom agent, so the session must carry requests' own
    default. If someone re-adds a branded UA here, every ESPN sport goes dark."""
    assert ESPNSource.user_agent is None
    src = ESPNSource(None)
    ua = src._session.headers.get("User-Agent") or ""
    assert "onus4" not in ua                      # not our branded agent
    assert "requests" in ua.lower()               # requests' default, unspoofed


def test_other_sources_still_identify_themselves():
    """The honest default is unchanged — only ESPN opts out, and only because
    the upstream refuses it."""
    assert DataSource.user_agent == "onus4/0.1 (research bot)"


def test_failed_slate_is_recorded_not_silently_empty():
    """A refused fetch returns no games AND says why — the flag the board reads
    to show 'source error' instead of a quiet, wrong 'no games today'."""
    data = BasketballData(_Boom(), WNBA)
    assert data.slate("20260812") == []
    assert data.last_slate_error is not None
    assert "403" in data.last_slate_error


def test_genuine_off_day_records_no_error():
    """A real empty slate must NOT masquerade as a failure — otherwise the board
    would cry 'source down' on every off-day."""
    data = BasketballData(_Fine([]), WNBA)
    assert data.slate("20260812") == []
    assert data.last_slate_error is None


def test_successful_slate_clears_a_previous_error():
    """Recovery is visible too: once a fetch succeeds the error must clear, so a
    healed feed stops showing the error banner."""
    data = BasketballData(_Boom(), WNBA)
    data.slate("20260812")
    assert data.last_slate_error is not None
    data._src = _Fine([{"record_type": "game", "game_id": "1"}])
    assert len(data.slate("20260812")) == 1
    assert data.last_slate_error is None
