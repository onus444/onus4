"""Trade-fresh team resolution from today's lineups (#7)."""

import types

from niches.mlb.roster_context import resolve_team_id


class _LineupAPI:
    """Returns a posted lineup placing player 592450 on the home side of pk 5."""

    def get_game_lineup(self, pk):
        if int(pk) != 5:
            return None
        return {
            "confirmed": True,
            "home": {"pitcher_id": 1, "batting_order": [
                {"order": 3, "player_id": 592450, "name": "Juan Soto"}]},
            "away": {"pitcher_id": 2, "batting_order": [
                {"order": 1, "player_id": 700, "name": "Other Guy"}]},
        }


def _slate(games):
    return types.SimpleNamespace(games=lambda: games)


def _ctx(api):
    return {"mlb_stats_api": api}


def test_resolves_team_from_todays_lineup_by_id():
    slate = _slate([{"game_id": 5, "home_id": 147, "away_id": 121}])
    tid = resolve_team_id("Juan Soto", {"subject_player_id": 592450},
                          _ctx(_LineupAPI()), slate)
    assert tid == 147


def test_resolves_team_from_todays_lineup_by_name():
    slate = _slate([{"game_id": 5, "home_id": 147, "away_id": 121}])
    tid = resolve_team_id("Juan Soto", {}, _ctx(_LineupAPI()), slate)
    assert tid == 147


def test_abstains_when_player_not_in_any_lineup():
    slate = _slate([{"game_id": 5, "home_id": 147, "away_id": 121}])
    tid = resolve_team_id("Nobody Here", {}, _ctx(_LineupAPI()), slate)
    assert tid is None


def test_abstains_without_slate():
    assert resolve_team_id("Juan Soto", {}, _ctx(_LineupAPI()), None) is None


def test_lineup_overrides_stale_store_team():
    # Player traded: today's lineup says home_id 147; the prop_game path will
    # call this BEFORE the store fallback, so the fresh team wins.
    slate = _slate([{"game_id": 5, "home_id": 147, "away_id": 121}])
    tid = resolve_team_id("Juan Soto", {"subject_player_id": 592450},
                          _ctx(_LineupAPI()), slate)
    assert tid == 147
