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
        # Opt out of marketing-only so the operational alerts are emitted.
        niche = _niche_with(
            slate, mem,
            config=types.SimpleNamespace(kalshi_pipeline_enabled=True,
                                         mlb_discord_marketing_only=False))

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
        # the kalshi flag) — the thing this test is about. Marketing-only off so
        # the operational alerts (the slate preview) are emitted.
        niche = _niche_with(
            slate, mem,
            config=types.SimpleNamespace(kalshi_pipeline_enabled=True,
                                         mlb_discord_marketing_only=False))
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


def _fake_cards(player="Ace", firm=False):
    """One pitcher-K card; ``firm=True`` means a market line has priced it
    (calibrated_prob set) — required for a card to STAGE final."""
    card = {"player": player, "market_type": "player_strikeouts",
            "side": "YES", "headline": f"BACK — {player}"}
    if firm:
        card["calibrated_prob"] = 0.61
    return [card]


def test_confirmed_lineup_build_is_final_published_and_built_once(monkeypatch):
    # A confirmed-lineup ready build is FINAL: cached for the dashboard, frozen
    # into the immutable output_feed, and not rebuilt again.
    from niches.mlb.thesis_build import ThesisBuild, READY
    now = 1_000_000.0
    mem = MarketMemory(":memory:")
    try:
        slate = _Slate(_game(now))            # 30 min out → inside the window
        niche = _niche_with(slate, mem)
        calls = []
        monkeypatch.setattr(
            niche, "_build_thesis",
            lambda g, ctx, mo: calls.append(g.get("game_id"))
            or ThesisBuild(READY, _fake_cards(firm=True), lineups_confirmed=True))
        niche._refresh_game_theses(slate, {"memory": mem}, now)
        env = mem.system.get_system_state("mlb_game_theses")["1"]
        assert env["status"] == "ready" and env["cards"][0]["player"] == "Ace"
        assert env["final"] is True and env["feed_published"] is True
        assert mem.output_feed.count() == 1        # frozen into the feed
        # Final → the second pass skips the build.
        niche._refresh_game_theses(slate, {"memory": mem}, now)
        assert calls == [1]
    finally:
        mem.close()


def test_pre_lineup_pitcher_build_publishes_preliminary_then_matures(monkeypatch):
    # A starters-only ready build (no confirmed lineups) 30 min out publishes its
    # lineup-INDEPENDENT pitcher-strikeout angle EARLY as a preliminary call —
    # the same good data, honestly labelled — and keeps re-attempting so it can
    # MATURE IN PLACE to the final, lineup-confirmed call under the same angle_id.
    from niches.mlb.thesis_build import ThesisBuild, READY
    now = 1_000_000.0
    mem = MarketMemory(":memory:")
    try:
        slate = _Slate(_game(now))            # 30 min out, > final_publish (5m)
        niche = _niche_with(slate, mem)
        calls = []
        monkeypatch.setattr(
            niche, "_build_thesis",
            lambda g, ctx, mo: calls.append(1)
            or ThesisBuild(READY, _fake_cards(), lineups_confirmed=False))
        niche._refresh_game_theses(slate, {"memory": mem}, now)
        env = mem.system.get_system_state("mlb_game_theses")["1"]
        assert env["status"] == "ready"        # dashboard shows the early call
        assert env["final"] is False and env["feed_published"] is True
        assert env["stage"] == "preliminary"
        assert mem.output_feed.count() == 1    # published EARLY as preliminary
        prelim_id = mem.output_feed.recent()[0]["angle_id"]
        assert mem.output_feed.recent()[0]["stage"] == "preliminary"
        # Not graded yet — a preliminary call is feed-only until it matures.
        assert mem.mlb_thesis.recent_angles(limit=10) == []
        # Re-attempted next scan (not final) — keeps trying for the lineup upgrade.
        niche._refresh_game_theses(slate, {"memory": mem}, now)
        assert calls == [1, 1]
        # Lineups post → the build is final: the SAME angle matures in place (no
        # new row), is now graded, and the game stops rebuilding.
        monkeypatch.setattr(
            niche, "_build_thesis",
            lambda g, ctx, mo: ThesisBuild(READY, _fake_cards(firm=True),
                                           lineups_confirmed=True))
        niche._refresh_game_theses(slate, {"memory": mem}, now)
        assert mem.output_feed.count() == 1              # matured, not duplicated
        matured = mem.output_feed.get_angle(prelim_id)
        assert matured["stage"] == "final"               # same id, now final
        assert mem.system.get_system_state("mlb_game_theses")["1"]["final"]
        assert len(mem.mlb_thesis.recent_angles(limit=10)) == 1   # now graded
    finally:
        mem.close()


def test_imminent_first_pitch_publishes_best_effort(monkeypatch):
    # Within the tight final-publish window (<=5 min) with no lineups, the
    # best-effort build IS frozen — first pitch is here and it's the final answer.
    from niches.mlb.thesis_build import ThesisBuild, READY
    now = 1_000_000.0
    mem = MarketMemory(":memory:")
    try:
        slate = _Slate(_game(now, game_datetime=_iso(now + 120)))   # 2 min out
        niche = _niche_with(slate, mem)
        monkeypatch.setattr(
            niche, "_build_thesis",
            lambda g, ctx, mo: ThesisBuild(READY, _fake_cards(),
                                           lineups_confirmed=False))
        niche._refresh_game_theses(slate, {"memory": mem}, now)
        env = mem.system.get_system_state("mlb_game_theses")["1"]
        assert env["final"] is True and mem.output_feed.count() == 1
    finally:
        mem.close()


def test_refresh_game_theses_retries_while_pending(monkeypatch):
    # A pending build (lineups/data not in yet) caches nothing, so the next scan
    # retries — the system keeps genuinely trying a coming-up game.
    from niches.mlb.thesis_build import ThesisBuild, PENDING, READY
    now = 1_000_000.0
    mem = MarketMemory(":memory:")
    try:
        slate = _Slate(_game(now))
        niche = _niche_with(slate, mem)
        monkeypatch.setattr(niche, "_build_thesis",
                            lambda g, ctx, mo: ThesisBuild(PENDING, reason="x"))
        niche._refresh_game_theses(slate, {"memory": mem}, now)
        assert not mem.system.get_system_state("mlb_game_theses")
        # Cast resolves → the retry caches a ready verdict.
        monkeypatch.setattr(niche, "_build_thesis",
                            lambda g, ctx, mo: ThesisBuild(READY, _fake_cards()))
        niche._refresh_game_theses(slate, {"memory": mem}, now)
        assert mem.system.get_system_state("mlb_game_theses")["1"]["cards"]
    finally:
        mem.close()


def test_refresh_game_theses_caches_empty_verdict_and_stops(monkeypatch):
    # A definitive 'empty' verdict IS cached (so the board/Discord can clearly say
    # 'no angles') and isn't retried.
    from niches.mlb.thesis_build import ThesisBuild, EMPTY
    now = 1_000_000.0
    mem = MarketMemory(":memory:")
    try:
        slate = _Slate(_game(now))
        niche = _niche_with(slate, mem)
        calls = []
        # A lineups-confirmed empty verdict is FINAL — the cast resolved and
        # nothing cleared, so it's cached and not retried.
        monkeypatch.setattr(
            niche, "_build_thesis",
            lambda g, ctx, mo: calls.append(1)
            or ThesisBuild(EMPTY, reason="no usable data",
                           lineups_confirmed=True))
        niche._refresh_game_theses(slate, {"memory": mem}, now)
        env = mem.system.get_system_state("mlb_game_theses")["1"]
        assert env["status"] == "empty" and env["reason"] == "no usable data"
        assert env["final"] is True
        niche._refresh_game_theses(slate, {"memory": mem}, now)
        assert calls == [1]                   # final → not retried
    finally:
        mem.close()


def test_refresh_game_theses_skips_out_of_window(monkeypatch):
    # A game beyond the preliminary window (default 4h) gets no verdict yet — the
    # early read covers it until it enters the window.
    from niches.mlb.thesis_build import ThesisBuild, READY
    now = 1_000_000.0
    mem = MarketMemory(":memory:")
    try:
        far = _Slate(_game(now, game_datetime=_iso(now + 5 * 3600)))  # 5h out
        niche = _niche_with(far, mem)
        monkeypatch.setattr(niche, "_build_thesis",
                            lambda g, ctx, mo: ThesisBuild(READY, _fake_cards()))
        niche._refresh_game_theses(far, {"memory": mem}, now)
        assert not mem.system.get_system_state("mlb_game_theses")
        assert mem.output_feed.count() == 0
    finally:
        mem.close()
