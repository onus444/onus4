"""Doubleheader-safe game resolution — never price the wrong game (#2)."""

from niches.mlb.game_disambiguation import disambiguate_game
from niches.mlb.prop_game import resolve_prop_game
from niches.mlb.slate import MLBSlate


def _g1():
    return {"game_id": 111, "game_num": 1, "game_date": "2026-06-20",
            "game_datetime": "2026-06-20T17:05:00Z",
            "home_id": 10, "away_id": 20, "home_team": "Pirates",
            "away_team": "Cubs",
            "probable_pitcher_home": "Paul Skenes",
            "probable_pitcher_home_id": 694973,
            "probable_pitcher_away": "Jameson Taillon",
            "probable_pitcher_away_id": 592836}


def _g2():
    return {"game_id": 222, "game_num": 2, "game_date": "2026-06-20",
            "game_datetime": "2026-06-20T23:35:00Z",
            "home_id": 10, "away_id": 20, "home_team": "Pirates",
            "away_team": "Cubs",
            "probable_pitcher_home": "Bailey Falter",
            "probable_pitcher_home_id": 700001,
            "probable_pitcher_away": "Shota Imanaga",
            "probable_pitcher_away_id": 700002}


def test_single_candidate_returns_it():
    g, flags = disambiguate_game([_g1()], {})
    assert g["game_id"] == 111
    assert flags == []


def test_no_candidates():
    assert disambiguate_game([], {}) == (None, [])


def test_dh_resolves_to_game2_by_ticker_time():
    # Ticker says first pitch 23:35 UTC → must pick Game 2, not Game 1.
    meta = {"game_date": "2026-06-20", "game_time_utc": "2335"}
    g, flags = disambiguate_game([_g1(), _g2()], meta)
    assert g["game_id"] == 222
    assert flags == []


def test_dh_resolves_to_game1_by_ticker_time():
    meta = {"game_date": "2026-06-20", "game_time_utc": "1705"}
    g, flags = disambiguate_game([_g1(), _g2()], meta)
    assert g["game_id"] == 111


def test_dh_resolves_by_explicit_game_number():
    meta = {"game_date": "2026-06-20", "game_number": 2}
    g, flags = disambiguate_game([_g1(), _g2()], meta)
    assert g["game_id"] == 222


def test_dh_abstains_when_nothing_separates():
    # Same teams, same day, no ticker time and no game number → never guess.
    meta = {"game_date": "2026-06-20"}
    g, flags = disambiguate_game([_g1(), _g2()], meta)
    assert g is None
    assert flags == ["ambiguous_game"]


def test_cross_day_filters_by_date():
    g2_tomorrow = {**_g2(), "game_date": "2026-06-21",
                   "game_datetime": "2026-06-21T23:35:00Z"}
    meta = {"game_date": "2026-06-20"}
    g, flags = disambiguate_game([_g1(), g2_tomorrow], meta)
    assert g["game_id"] == 111
    assert flags == []


class _DHSlate(MLBSlate):
    def __init__(self, games):
        super().__init__(mlb_api=None)
        self._games = games

    def games(self):
        return self._games


def test_resolve_prop_game_pitcher_dh_picks_right_game():
    # Skenes starts Game 1 only — single candidate, resolves cleanly to Game 1.
    slate = _DHSlate([_g1(), _g2()])
    meta = {"market_type": "player_strikeouts",
            "subject_player_name": "Paul Skenes",
            "game_date": "2026-06-20", "game_time_utc": "1705"}
    game, patch = resolve_prop_game(meta, slate, {})
    assert game["game_id"] == 111
    assert patch["matched_game_pk"] == 111
    assert patch["home_team_id"] == 10


def test_resolve_prop_game_batter_dh_abstains_without_signal():
    slate = _DHSlate([_g1(), _g2()])
    # Batter on the Cubs (away_id 20), team stamped, but no time/number for DH.
    meta = {"market_type": "player_hits", "subject_player_name": "Ian Happ",
            "subject_player_team_id": 20, "game_date": "2026-06-20"}
    game, patch = resolve_prop_game(meta, slate, {})
    assert game is None
    assert patch == {}


def test_resolve_prop_game_batter_dh_picks_by_time():
    slate = _DHSlate([_g1(), _g2()])
    meta = {"market_type": "player_hits", "subject_player_name": "Ian Happ",
            "subject_player_team_id": 20, "game_date": "2026-06-20",
            "game_time_utc": "2335"}
    game, patch = resolve_prop_game(meta, slate, {})
    assert game["game_id"] == 222
    assert patch["matched_game_pk"] == 222
