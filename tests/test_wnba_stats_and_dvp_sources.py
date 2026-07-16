"""The two new basketball data sources over canned payloads: the official WNBA
Stats API (resultSets → flat rows, per-kind params, degrade-to-empty) and the
RotoWire defense-vs-position page (inline-JSON and HTML-table parses)."""

from data_sources.rotowire_wnba import RotoWireWNBASource
from data_sources.wnba_stats_api import WNBAStatsAPISource


class _Resp:
    def __init__(self, payload=None, text=""):
        self._payload = payload
        self.text = text
        self.status_code = 200

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class _Session:
    def __init__(self, payload=None, text=""):
        self.payload, self.text = payload, text
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": params or {},
                           "headers": headers or {}})
        return _Resp(self.payload, self.text)


def _stats_payload():
    return {"resultSets": [{
        "name": "LeagueDashTeamStats",
        "headers": ["TEAM_ID", "TEAM_NAME", "GP", "OPP_PTS", "OPP_REB",
                    "OPP_AST", "OPP_FG3M", "OPP_FG3A", "OPP_FG_PCT"],
        "rowSet": [
            [1611661313, "Chicago Sky", 20, 84.5, 36.2, 21.1, 8.9, 26.0, 0.451],
            [1611661320, "Seattle Storm", 21, 78.9, 32.0, 18.4, 7.1, 22.5, 0.42],
        ]}]}


def test_wnba_stats_flattens_result_set_and_requests_league_10():
    src = WNBAStatsAPISource(None)
    src._session = _Session(payload=_stats_payload())
    rows = src.get({"kind": "team_opponent", "season": "2026"})
    assert len(rows) == 2
    sky = next(r for r in rows if r["TEAM_NAME"] == "Chicago Sky")
    assert sky["OPP_REB"] == 36.2 and sky["record_type"] == "team_opponent"
    call = src._session.calls[0]
    assert call["params"]["LeagueID"] == "10"           # WNBA, not NBA
    assert call["params"]["MeasureType"] == "Opponent"
    assert call["params"]["Season"] == "2026"
    assert "stats.wnba.com" in call["url"]
    assert call["headers"].get("Referer") == "https://stats.wnba.com/"


def test_wnba_stats_kinds_map_to_measures_and_endpoints():
    src = WNBAStatsAPISource(None)
    src._session = _Session(payload=_stats_payload())
    src.get({"kind": "player_advanced"})
    call = src._session.calls[-1]
    assert "leaguedashplayerstats" in call["url"]
    assert call["params"]["MeasureType"] == "Advanced"


def test_wnba_stats_officials_and_degrade_to_empty():
    src = WNBAStatsAPISource(None)
    src._session = _Session(payload={"resultSets": [
        {"name": "Officials", "headers": ["OFFICIAL_ID", "FIRST_NAME"],
         "rowSet": [[9, "Amy"]]},
        {"name": "GameSummary", "headers": ["X"], "rowSet": [[1]]}]})
    rows = src.get({"kind": "officials", "game_id": "1022600123"})
    assert rows == [dict(OFFICIAL_ID=9, FIRST_NAME="Amy",
                         source="wnba_stats_api", record_type="officials",
                         fetched_at=rows[0]["fetched_at"],
                         game_id="1022600123")]

    class _DeadSession:
        def get(self, *a, **k):
            raise TimeoutError("cloud IP throttled")

    dead = WNBAStatsAPISource(None)
    dead._session = _DeadSession()
    assert dead.get({"kind": "team_advanced"}) == []    # neutral, never raises


def test_rotowire_parses_inline_json_grid():
    html = """<script>
      var data = [
        {"team": "Chicago Sky", "pos": "G", "pts": "22.4", "reb": 7.1,
         "ast": "9.8", "3pm": 4.2},
        {"team": "Chicago Sky", "pos": "F", "pts": 30.1, "reb": 15.0,
         "ast": 5.5, "3pm": 3.0},
        {"team": "Nope", "pos": "Q", "pts": 1}
      ];
    </script>"""
    src = RotoWireWNBASource(None)
    src._session = _Session(text=html)
    rows = src.get({})
    assert {(r["team"], r["position"]) for r in rows} == {
        ("Chicago Sky", "G"), ("Chicago Sky", "F")}     # bad pos dropped
    g = next(r for r in rows if r["position"] == "G")
    assert g["pts"] == 22.4 and g["ast"] == 9.8 and g["fg3m"] == 4.2


def test_rotowire_parses_plain_html_table_fallback():
    html = """
    <table>
      <tr><th>Team</th><th>Pos</th><th>PTS</th><th>REB</th><th>AST</th></tr>
      <tr><td>Seattle Storm</td><td>G</td><td>21.0</td><td>6.5</td>
          <td>10.2</td></tr>
      <tr><td>Seattle Storm</td><td>C</td><td>14.3</td><td>9.9</td>
          <td>1.8</td></tr>
    </table>"""
    src = RotoWireWNBASource(None)
    src._session = _Session(text=html)
    rows = src.get({})
    assert len(rows) == 2
    c = next(r for r in rows if r["position"] == "C")
    assert c["team"] == "Seattle Storm" and c["reb"] == 9.9


def test_rotowire_layout_change_degrades_to_empty():
    src = RotoWireWNBASource(None)
    src._session = _Session(text="<html><body>redesigned!</body></html>")
    assert src.get({}) == []
