"""MLB live board: today's games joined with the props the system follows, with
each prop carrying its standing recommendation. Shared by the game-start
notifications and the dashboard panel.
"""

from niches.mlb.live_board import build_live_board
from niches.mlb.slate import LIVE, PREGAME, MLBSlate
from store.market_memory import MarketMemory


def _iso(epoch):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(epoch, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def _game(now, **kw):
    g = {"game_id": 1, "game_datetime": _iso(now + 3600), "status": "Scheduled",
         "home_id": 10, "away_id": 20, "home_team": "Pirates", "away_team": "Cubs",
         "venue": "PNC Park", "probable_pitcher_home": "Paul Skenes",
         "probable_pitcher_home_id": 694973,
         "probable_pitcher_away": "Jameson Taillon"}
    g.update(kw)
    return g


def test_board_groups_followed_prop_under_its_game():
    now = 1_000_000.0
    game = _game(now)

    class _Slate(MLBSlate):
        def games(self):
            return [game]

    slate = _Slate(mlb_api=None, now_fn=lambda: now, pregame_hours=3.0)
    mem = MarketMemory(":memory:")
    try:
        mem.decisions.record_decision(
            "KXMLBSO-1", "mlb", direction="YES", probability=0.63,
            confidence=0.7, quant_model="mlb_pitcher_strikeouts_v1")
        followed = [{
            "market_id": "KXMLBSO-1",
            "metadata": {"market_type": "player_strikeouts",
                         "subject_player_name": "Paul Skenes", "threshold": 6.5},
        }]
        board = build_live_board(slate, followed, {"memory": mem},
                                 now_fn=lambda: now)

        assert len(board["games"]) == 1
        g = board["games"][0]
        assert g["state"] == PREGAME            # 1h out, within 3h window
        assert len(g["props"]) == 1
        prop = g["props"][0]
        assert prop["player"] == "Paul Skenes"
        assert prop["label"] == "Pitcher Strikeouts"
        assert prop["direction"] == "YES"
        assert prop["model_prob"] == 0.63
        assert board["unmatched_props"] == []
    finally:
        mem.close()


def test_board_attaches_edge_vs_market(config):
    now = 1_000_000.0
    game = _game(now)

    class _Slate(MLBSlate):
        def games(self):
            return [game]

    slate = _Slate(mlb_api=None, now_fn=lambda: now, pregame_hours=3.0)
    mem = MarketMemory(":memory:")
    try:
        from discovery.market_discovery import DiscoveredMarket
        mem.upsert_market(DiscoveredMarket(
            market_id="KXMLBSO-1", event_ticker="E", series_ticker="KXMLBSO",
            title="Skenes Ks", niche="mlb", closes_at="", yes_bid=40, yes_ask=44,
            volume=1, category="", metadata={}))
        mem.decisions.record_decision(
            "KXMLBSO-1", "mlb", direction="YES", probability=0.63,
            confidence=0.7, quant_model="mlb_pitcher_strikeouts_v1")
        # A recorded prediction carrying the market's implied price.
        mem.record_prediction("KXMLBSO-1", "mlb", {
            "model_prob": 0.63, "ai_adjusted_prob": 0.63, "implied_prob": 0.42,
            "net_edge": 0.18, "decision": "BET"})
        followed = [{
            "market_id": "KXMLBSO-1",
            "metadata": {"market_type": "player_strikeouts",
                         "subject_player_name": "Paul Skenes", "threshold": 6.5},
        }]
        board = build_live_board(slate, followed, {"memory": mem},
                                 now_fn=lambda: now)
        prop = board["games"][0]["props"][0]
        assert prop["implied_prob"] == 0.42
        assert abs(prop["net_edge"] - 0.21) < 1e-6   # 0.63 - 0.42 on the YES side
        assert prop["edge_bps"] == 2100
        # The ranker stamped a soft-spot score and the slate shortlist picked it
        # up (a confident YES with a 21c edge is a strong soft spot).
        assert prop["soft_spot_score"] > 0.5
        assert any(c["market_id"] == "KXMLBSO-1"
                   for c in board["top_candidates"])
    finally:
        mem.close()


def test_board_orders_live_before_pregame_and_lists_unmatched():
    now = 1_000_000.0
    live = _game(now, game_id=1, status="In Progress")
    pre = _game(now, game_id=2, game_datetime=_iso(now + 3600),
                probable_pitcher_home="Someone Else")

    class _Slate(MLBSlate):
        def games(self):
            return [pre, live]

    slate = _Slate(mlb_api=None, now_fn=lambda: now)
    mem = MarketMemory(":memory:")
    try:
        # A prop whose player isn't a probable starter today → unmatched.
        followed = [{
            "market_id": "KXMLBHR-1",
            "metadata": {"market_type": "player_home_run",
                         "subject_player_name": "Nobody Special"},
        }]
        board = build_live_board(slate, followed, {"memory": mem},
                                 now_fn=lambda: now)
        states = [g["state"] for g in board["games"]]
        assert states[0] == LIVE                # live sorts first
        assert len(board["unmatched_props"]) == 1
    finally:
        mem.close()
