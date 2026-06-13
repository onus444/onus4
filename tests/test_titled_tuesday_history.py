"""Sprint 7 §5b: Titled Tuesday history — backfill, rating-tier lookup,
empirical per-player win rate."""

import time

import pytest

from data_sources.base import DataSource
from niches.chess.titled_tuesday_history import TitledTuesdayHistory
from store.market_memory import MarketMemory


class StubTTSource(DataSource):
    """A chess.com stub that returns canned standings for any tournament id."""

    name = "chesscom"

    def __init__(self, standings_by_id):
        super().__init__()
        self._by_id = standings_by_id     # tournament_id -> [result dicts]

    def fetch(self, query):
        return query

    def normalize(self, raw):
        return []

    # The history fetcher uses the convenience method, not get().
    def get_tournament_results(self, tournament_id):
        return self._by_id.get(tournament_id, [])


def _standings(handles_places_ratings):
    return [{"handle": h, "final_place": p, "rating_at_event": r, "score": 9.0}
            for h, p, r in handles_places_ratings]


@pytest.fixture
def memory():
    mem = MarketMemory(":memory:")
    yield mem
    mem.close()


def test_backfill_stores_events_and_is_idempotent(memory):
    # Build a source that answers the most-recent late/early TT ids.
    hist = TitledTuesdayHistory(memory=memory, chesscom=None)
    dates = hist._tuesday_dates(1)
    date = dates[0]
    standings = _standings([("hikaru", 1, 3200), ("magnus", 2, 3180),
                            ("fabiano", 3, 3050)])
    src = StubTTSource({
        f"late-titled-tuesday-blitz-{date}": standings,
        f"early-titled-tuesday-blitz-{date}": standings,
    })
    hist.chesscom = src

    n = hist.backfill(weeks=1)
    assert n == 2                       # late + early stored
    assert memory.tt_event_count() == 2
    # Idempotent: a second backfill stores nothing new.
    assert hist.backfill(weeks=1) == 0


def test_handle_winrate(memory):
    # hikaru wins 2 of 3 events; nobody else wins.
    memory.record_tt_results("d1", [{"handle": "hikaru", "final_place": 1,
                                     "rating_at_event": 3200, "score": 10}])
    memory.record_tt_results("d2", [{"handle": "hikaru", "final_place": 1,
                                     "rating_at_event": 3200, "score": 10}])
    memory.record_tt_results("d3", [{"handle": "hikaru", "final_place": 5,
                                     "rating_at_event": 3200, "score": 8}])
    wr, n = memory.get_tt_handle_winrate("hikaru")
    assert n == 3
    assert wr == pytest.approx(2 / 3)


def test_rating_band_winrate(memory):
    # 10 players near rating 2700; 1 of them won an event.
    rows = []
    for i in range(10):
        rows.append({"handle": f"p{i}", "final_place": (1 if i == 0 else i + 2),
                     "rating_at_event": 2700 + (i - 5), "score": 9})
    memory.record_tt_results("evt", rows)
    wr, n = memory.get_tt_rating_band_winrate(2700, band=50)
    assert n == 10
    assert wr == pytest.approx(0.1)
    # A far-off rating band has no entries.
    wr2, n2 = memory.get_tt_rating_band_winrate(1500, band=50)
    assert n2 == 0 and wr2 is None


def test_backfill_uses_crosswalk_rating_when_missing(memory):
    # Standings omit ratings; the bootstrapped crosswalk fills them in so the
    # rating-tier table is still usable.
    memory.set_player_handle("Hikaru Nakamura", handle="hikaru",
                             platform="chesscom", blitz_rating=3200)
    hist = TitledTuesdayHistory(memory=memory, chesscom=None)
    date = hist._tuesday_dates(1)[0]
    standings = [{"handle": "hikaru", "final_place": 1,
                  "rating_at_event": None, "score": 10}]
    hist.chesscom = StubTTSource({
        f"late-titled-tuesday-blitz-{date}": standings})
    hist.backfill(weeks=1)
    wr, n = memory.get_tt_rating_band_winrate(3200, band=50)
    assert n >= 1                       # rating backfilled from the crosswalk
