"""The match-winner model cross-validates the ticker pairing against the MLB
schedule: it overrides home/away from the API when they're published, and
abstains when the published slate contradicts the encoded matchup."""

import types

from data_normalization.normalizers.mlb_stats_api import MLBStatsAPINormalizer
from niches.mlb.models.match_winner import MLBMatchWinnerModel
from niches.mlb.team_resolver import MLBTeamResolver


def _market(mid="KXMLBGAME-26JUN18LADNYY-NYY"):
    return types.SimpleNamespace(market_id=mid, venue="paper",
                                 yes_bid=None, yes_ask=None)


class _FakeAPI:
    def __init__(self, team_stats, games):
        self._t = team_stats
        self._games = games

    def get_team_season_stats(self, team_id, season=None):
        return self._t.get(team_id)

    def get_pitcher_season_stats(self, pid, season=None):
        return None

    def get_schedule(self, start, end=None):
        return list(self._games)


def _ctx(api):
    return {"mlb_stats_api": api, "mlb_team_resolver": MLBTeamResolver(),
            "memory": None,
            "normalizers": {"mlb_stats_api": MLBStatsAPINormalizer(api)},
            "data_sources_consulted": []}


# NYY = 147, LAD = 119. Equal-strength teams so the ONLY signal is home field.
_EVEN_STATS = {
    147: {"runs_scored": 700, "runs_allowed": 700, "games_played": 80},
    119: {"runs_scored": 700, "runs_allowed": 700, "games_played": 80},
}
# Ticker says NYY is home (is_home True). The schedule says otherwise.
_META = {"subject_team": "NYY", "opponent_team": "LAD", "is_home": True,
         "game_date": "2026-06-18"}


def _game(home_id, away_id, date="2026-06-18"):
    return {"game_id": 1, "game_date": date, "game_datetime": f"{date}T02:10:00Z",
            "home_id": home_id, "away_id": away_id, "venue": "Dodger Stadium"}


def test_schedule_overrides_ticker_home_away():
    # Schedule: LAD (119) hosts NYY (147) — the OPPOSITE of the ticker's is_home.
    api = _FakeAPI(_EVEN_STATS, [_game(home_id=119, away_id=147)])
    pred = MLBMatchWinnerModel().predict(_market(), dict(_META), _ctx(api))
    assert pred is not None
    # Authoritative home is LAD, so the subject NYY is AWAY → is_home False and
    # the home-field bonus is negative for the subject.
    assert pred.features["is_home"] is False
    assert pred.features["home_field"] < 0
    assert pred.features["schedule_status"] == "matched"
    assert pred.quant_prob < 0.5     # even teams, subject on the road


def test_abstains_on_schedule_mismatch():
    # The 18th IS published, but NYY's opponent that day is BOS (111), not LAD.
    api = _FakeAPI(_EVEN_STATS, [_game(home_id=111, away_id=147)])
    pred = MLBMatchWinnerModel().predict(_market(), dict(_META), _ctx(api))
    assert pred is None


def test_far_future_unpublished_keeps_ticker_home_away():
    # Empty schedule (far-future date) → trust the ticker; still predicts.
    api = _FakeAPI(_EVEN_STATS, [])
    pred = MLBMatchWinnerModel().predict(_market(), dict(_META), _ctx(api))
    assert pred is not None
    assert pred.features["is_home"] is True          # from the ticker
    assert pred.features["schedule_status"] == "not_published"
