"""platform_stats: real cumulative cross-sport totals for the homepage bar —
monotonic (a purge never lowers them), identical on both feeds, and omitting
any count that isn't real yet rather than guessing."""

from output_feed import build_feed
from output_feed.platform_stats import (bump_platform_stats, platform_stats)
from store.market_memory import MarketMemory


def _score(mem, sport, game_pk, player, market_type="player_points",
           publish=True):
    """Score one player line into a sport's ledger and (optionally) publish an
    angle for it — the real write path the tally counts."""
    repo = getattr(mem, f"{sport}_thesis")
    card = {"game_pk": game_pk, "player": player, "player_id": hash(player) % 9999,
            "market_type": market_type, "side": "YES", "line": 1.5,
            "threshold_mode": "at_least", "model_prob": 0.6, "confidence": 0.6,
            "headline": "h", "reasons": []}
    repo.record(card)
    if publish:
        from output_feed.publisher import publish_game_angles
        publish_game_angles(mem, {"game_id": game_pk, "home_team": "H",
                                  "away_team": "A"}, [card], final=True,
                            sport=sport)


def test_counts_are_real_cumulative_and_cross_sport():
    mem = MarketMemory(":memory:")
    try:
        # 3 MLB lines across 2 games (one game, two markets), 2 WNBA lines in 1.
        _score(mem, "mlb", 100, "Aaron Judge", "player_home_run")
        _score(mem, "mlb", 100, "Aaron Judge", "player_total_bases")
        _score(mem, "mlb", 101, "Mookie Betts")
        _score(mem, "wnba", 900, "A'ja Wilson")
        _score(mem, "wnba", 900, "Caitlin Clark")
        bump_platform_stats(mem)
        s = platform_stats(mem)
        assert s["player_performances"] == 5      # every line, both sports
        assert s["games_analyzed"] == 3           # 100, 101, 900
        assert s["angles_baked"] == 5             # every published angle
        assert s["updated_label"] == "Every day"
        assert isinstance(s["last_updated"], int)
    finally:
        mem.close()


def test_monotonic_never_regresses_after_a_purge():
    mem = MarketMemory(":memory:")
    try:
        for i in range(4):
            _score(mem, "mlb", 200 + i, f"Player{i}")
        bump_platform_stats(mem)
        before = platform_stats(mem)
        assert before["player_performances"] == 4 and before["angles_baked"] == 4

        # A wipe drops the live counts to zero…
        mem.mlb_thesis.purge_all()
        mem.output_feed.purge_all()
        after = platform_stats(mem)
        # …but the published totals hold at the high-water mark (never regress).
        assert after["player_performances"] == 4
        assert after["angles_baked"] == 4
        assert after["games_analyzed"] == 4
        # And a bump after the purge does NOT lower the mark.
        bump_platform_stats(mem)
        assert platform_stats(mem)["player_performances"] == 4
    finally:
        mem.close()


def test_a_zero_count_is_omitted_not_guessed():
    mem = MarketMemory(":memory:")
    try:
        # Nothing scored → no real numbers → only the label ships.
        s = platform_stats(mem)
        assert "player_performances" not in s and "angles_baked" not in s
        assert "games_analyzed" not in s
        assert s["updated_label"] == "Every day"
    finally:
        mem.close()


def test_the_feed_carries_an_identical_object_on_both_sports():
    mem = MarketMemory(":memory:")
    try:
        _score(mem, "mlb", 300, "Judge")
        _score(mem, "wnba", 901, "Wilson")
        bump_platform_stats(mem)
        mlb_feed = build_feed(mem, board={"as_of": 1.0, "games": []},
                              now_fn=lambda: 1000.0, sport="mlb")
        wnba_feed = build_feed(mem, board={"as_of": 1.0, "games": []},
                               now_fn=lambda: 1000.0, sport="wnba")
        # Platform-wide: same totals regardless of which sport's feed.
        assert mlb_feed["platform_stats"] == wnba_feed["platform_stats"]
        assert mlb_feed["platform_stats"]["player_performances"] == 2
        assert mlb_feed["platform_stats"]["games_analyzed"] == 2
    finally:
        mem.close()


def test_the_feed_read_never_writes_the_high_water_mark():
    mem = MarketMemory(":memory:")
    try:
        _score(mem, "mlb", 400, "Judge")
        # A pure READ (build_feed) shows the live count but must NOT persist a
        # high-water mark — only the write path (bump) does that.
        build_feed(mem, board={"as_of": 1.0, "games": []},
                   now_fn=lambda: 1.0, sport="mlb")
        assert mem.system.get_system_state("platform_stats_hwm") is None
        # The read still reports the real live number.
        assert platform_stats(mem)["player_performances"] == 1
    finally:
        mem.close()
