"""Chess.com normalizer: rating/game records become a canonical PlayerStats with
ratings + recent_games in extras; missing player / time-control get reasons."""

from data_normalization.normalizers.chesscom import ChessCOMNormalizer


class _FakeChess:
    def __init__(self, ratings, games=None, raises=False):
        self._ratings = ratings
        self._games = games or []
        self._raises = raises

    def get(self, query):
        if self._raises:
            raise RuntimeError("boom")
        if query.get("kind") == "player":
            return self._ratings
        if query.get("kind") == "recent_games":
            return self._games
        return []


def _rating(user, tc="blitz", rating=2800):
    return {"player": user, "time_control": tc, "rating": rating,
            "rd": 40, "games": 5000, "prov": False}


def test_disabled_when_source_missing():
    ps = ChessCOMNormalizer(None).get_player_stats("hikaru", "blitz")
    assert ps.meta.is_empty and ps.meta.empty_reason == "disabled"


def test_entity_not_found_when_no_ratings():
    ps = ChessCOMNormalizer(_FakeChess([])).get_player_stats("ghost", "blitz")
    assert ps.meta.is_empty and ps.meta.empty_reason == "entity_not_found"


def test_source_unavailable_on_exception():
    ps = ChessCOMNormalizer(_FakeChess([], raises=True)).get_player_stats(
        "hikaru", "blitz")
    assert ps.meta.is_empty and ps.meta.empty_reason == "source_unavailable"


def test_missing_time_control_is_source_returned_empty():
    src = _FakeChess([_rating("hikaru", tc="rapid")])
    ps = ChessCOMNormalizer(src).get_player_stats("hikaru", "blitz")
    assert ps.meta.is_empty and ps.meta.empty_reason == "source_returned_empty"


def test_populated_carries_ratings_and_games():
    src = _FakeChess([_rating("hikaru")], games=[{"id": 1}, {"id": 2}])
    ps = ChessCOMNormalizer(src).get_player_stats("hikaru", "blitz")
    assert not ps.meta.is_empty
    assert ps.player_name == "hikaru"
    assert len(ps.extras["ratings"]) == 1
    assert len(ps.extras["recent_games"]) == 2
    assert ps.extras["rating"] == 2800
    assert ps.games_played == 5000
