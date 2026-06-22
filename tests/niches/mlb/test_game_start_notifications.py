"""MLB game-driven deliveries: the niche's once-per-scan hook publishes the live
board to system_state, posts a daily slate preview once per day, delivers each
game's props-ready card inside the lead window (~1h out), and a 'now live' card on
the transition — all deduped persistently so each fires once.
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


def test_props_card_fires_once_within_lead_window():
    now = 1_000_000.0
    mem = MarketMemory(":memory:")
    try:
        slate = _Slate(_game(now))   # 30 min out, default 60-min lead
        # The props-ready card is the Kalshi bet list — enable that pipeline.
        niche = _niche_with(
            slate, mem,
            config=types.SimpleNamespace(kalshi_pipeline_enabled=True))

        first = niche.due_notifications(now)
        titles = [s["embed"]["title"] for s in first]
        # Both the once-a-day slate preview and the game's props-ready card fire
        # on the first scan of the day.
        assert any("Today's slate" in t for t in titles)
        assert any("bet these" in t for t in titles)
        # The board was published for the dashboard.
        board = mem.system.get_system_state("mlb_live_board")
        assert board and board["games"][0]["game_pk"] == 1
        # Deduped: a second scan in the same window emits nothing.
        assert niche.due_notifications(now + 60) == []
    finally:
        mem.close()


def test_no_props_card_outside_lead_window_then_live_card():
    now = 1_000_000.0
    mem = MarketMemory(":memory:")
    try:
        # 3 hours out → outside the 60-min lead window: only the slate preview.
        far = _game(now, game_datetime=_iso(now + 3 * 3600))
        slate = _Slate(far)
        # Pipeline on, so the absence of the props card is the window gate (not
        # the kalshi flag) — the thing this test is about.
        niche = _niche_with(
            slate, mem,
            config=types.SimpleNamespace(kalshi_pipeline_enabled=True))
        first = niche.due_notifications(now)
        titles = [s["embed"]["title"] for s in first]
        assert any("Today's slate" in t for t in titles)
        assert not any("bet these" in t for t in titles)

        # Now the same game is live → one 'now live' card, once (the preview was
        # already sent for today).
        far["status_state"] = "live"
        live_specs = niche.due_notifications(now + 3 * 3600)
        assert len(live_specs) == 1
        assert "NOW LIVE" in live_specs[0]["embed"]["title"]
        assert niche.due_notifications(now + 3 * 3600 + 60) == []
    finally:
        mem.close()


def _fake_cards(player="Ace"):
    return [{"player": player, "market_type": "player_strikeouts",
             "side": "YES", "headline": f"BACK — {player}"}]


def test_refresh_game_theses_caches_in_window_and_builds_once(monkeypatch):
    # A fresh start backfills angles for an in-window game into the dashboard
    # cache (mlb_game_theses), and builds each game exactly once.
    now = 1_000_000.0
    mem = MarketMemory(":memory:")
    try:
        slate = _Slate(_game(now))            # 30 min out → inside the window
        niche = _niche_with(slate, mem)
        calls = []
        monkeypatch.setattr(niche, "_build_thesis_cards",
                            lambda g, ctx: calls.append(g.get("game_id"))
                            or _fake_cards())
        niche._refresh_game_theses(slate, {"memory": mem}, now)
        cached = mem.system.get_system_state("mlb_game_theses")
        assert cached and cached["1"][0]["player"] == "Ace"
        # Already cached → the second pass skips the build.
        niche._refresh_game_theses(slate, {"memory": mem}, now)
        assert calls == [1]
    finally:
        mem.close()


def test_refresh_game_theses_retries_when_cast_unresolved(monkeypatch):
    # An empty build (lineup not posted yet) caches nothing, so the next scan
    # retries — the self-healing behavior behind "angles on a mid-day start".
    now = 1_000_000.0
    mem = MarketMemory(":memory:")
    try:
        slate = _Slate(_game(now))
        niche = _niche_with(slate, mem)
        monkeypatch.setattr(niche, "_build_thesis_cards", lambda g, ctx: [])
        niche._refresh_game_theses(slate, {"memory": mem}, now)
        assert not mem.system.get_system_state("mlb_game_theses")
        # Cast resolves → the retry caches it.
        monkeypatch.setattr(niche, "_build_thesis_cards",
                            lambda g, ctx: _fake_cards())
        niche._refresh_game_theses(slate, {"memory": mem}, now)
        assert mem.system.get_system_state("mlb_game_theses")["1"]
    finally:
        mem.close()


def test_refresh_game_theses_skips_out_of_window(monkeypatch):
    # A game still hours away gets no angles yet (the early read covers it).
    now = 1_000_000.0
    mem = MarketMemory(":memory:")
    try:
        far = _Slate(_game(now, game_datetime=_iso(now + 3 * 3600)))  # 3h out
        niche = _niche_with(far, mem)
        monkeypatch.setattr(niche, "_build_thesis_cards",
                            lambda g, ctx: _fake_cards())
        niche._refresh_game_theses(far, {"memory": mem}, now)
        assert not mem.system.get_system_state("mlb_game_theses")
    finally:
        mem.close()
