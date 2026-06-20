"""MLB game-start notifications: the niche's once-per-scan hook publishes the
live board to system_state and emits a 'first pitch soon' alert inside the lead
window (then 'now live'), deduped persistently so each game alerts once.
"""

import types
from datetime import datetime, timezone

from niches.mlb.niche import MLBNiche
from store.market_memory import MarketMemory


def _iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


class _Slate:
    """Minimal slate stand-in: one game whose state/time the test controls."""

    def __init__(self, game):
        self._game = game

    def games(self):
        return [self._game]

    def game_state(self, game):
        return game.get("status_state", "scheduled")

    def is_actionable(self, game):
        return True


def _niche_with(slate, mem, config=None):
    niche = MLBNiche(config=config or types.SimpleNamespace())
    niche.memory = mem
    # Stub the context so no real data sources are touched.
    niche._build_context = lambda: {"memory": mem, "mlb_slate": slate,
                                    "mlb_stats_api": None}
    return niche


def _game(now, **kw):
    g = {"game_id": 1, "game_datetime": _iso(now + 1800),  # 30 min out
         "status_state": "pregame", "home_id": 10, "away_id": 20,
         "home_team": "Pirates", "away_team": "Cubs", "venue": "PNC Park"}
    g.update(kw)
    return g


def test_pregame_alert_fires_once_within_lead_window():
    now = 1_000_000.0
    mem = MarketMemory(":memory:")
    try:
        slate = _Slate(_game(now))   # 30 min out, default 45-min lead
        niche = _niche_with(slate, mem)

        first = niche.due_notifications(now)
        assert len(first) == 1
        assert "First pitch soon" in first[0]["embed"]["title"]
        # The board was published for the dashboard.
        board = mem.system.get_system_state("mlb_live_board")
        assert board and board["games"][0]["game_pk"] == 1
        # Deduped: a second scan in the same window emits nothing.
        assert niche.due_notifications(now + 60) == []
    finally:
        mem.close()


def test_no_alert_outside_lead_window_then_live_alert():
    now = 1_000_000.0
    mem = MarketMemory(":memory:")
    try:
        # 3 hours out → outside the 45-min lead window, no pregame alert.
        far = _game(now, game_datetime=_iso(now + 3 * 3600))
        slate = _Slate(far)
        niche = _niche_with(slate, mem)
        assert niche.due_notifications(now) == []

        # Now the same game is live → one 'now live' alert, once.
        far["status_state"] = "live"
        live_specs = niche.due_notifications(now + 3 * 3600)
        assert len(live_specs) == 1
        assert "NOW LIVE" in live_specs[0]["embed"]["title"]
        assert niche.due_notifications(now + 3 * 3600 + 60) == []
    finally:
        mem.close()
