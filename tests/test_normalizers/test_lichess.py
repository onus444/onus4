"""Lichess normalizer: same canonical PlayerStats contract as Chess.com so the
chess niche treats both sources identically."""

from data_normalization.normalizers.lichess import LichessNormalizer


class _FakeLichess:
    def __init__(self, ratings, games=None):
        self._ratings = ratings
        self._games = games or []

    def get(self, query):
        if query.get("kind") == "player":
            return self._ratings
        if query.get("kind") == "recent_games":
            return self._games
        return []


def test_disabled_when_source_missing():
    ps = LichessNormalizer(None).get_player_stats("drnykterstein", "blitz")
    assert ps.meta.is_empty and ps.meta.empty_reason == "disabled"


def test_entity_not_found():
    ps = LichessNormalizer(_FakeLichess([])).get_player_stats("ghost", "blitz")
    assert ps.meta.is_empty and ps.meta.empty_reason == "entity_not_found"


def test_populated():
    rating = {"player": "drnykterstein", "time_control": "blitz",
              "rating": 3200, "rd": 45, "games": 9000, "prov": False}
    src = _FakeLichess([rating], games=[{"id": 1}])
    ps = LichessNormalizer(src).get_player_stats("DrNykterstein", "blitz")
    assert not ps.meta.is_empty
    assert ps.extras["rating"] == 3200
    assert ps.extras["recent_games"] == [{"id": 1}]
    assert ps.meta.source_name == "lichess"
