"""The public read-only feed route (WS-D): serves the frozen contract over HTTP,
read-only, per-game angle reveal keyed to game_pk. Uses the on-disk memory DB so
the read store's mode=ro connection is exercised for real."""

import pytest

from output_feed import FeedReadStore, build_feed, publish_game_angles

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from store.market_memory import MarketMemory  # noqa: E402


def _card(player="Aaron Judge", market_type="player_home_run", pk=776541,
          verdict="+EV"):
    return {"game_pk": pk, "player": player, "player_id": 592450,
            "player_team": "NYY", "market_type": market_type, "side": "YES",
            "line": 1, "threshold_mode": "at_least", "line_label": "1+ HR",
            "headline": f"BACK — {player}", "model_prob": 0.19,
            "confidence": 0.74, "strength": "strong", "market_verdict": verdict,
            "predictability_tier": "medium", "predictability_score": 0.55,
            "reasons": ["a reason"], "evidence": {"validation_flags": []}}


def _seed(path):
    mem = MarketMemory(path)
    game = {"game_id": 776541, "home_team": "Toronto Blue Jays",
            "away_team": "New York Yankees",
            "game_datetime": "2026-07-03T23:07:00Z"}
    publish_game_angles(mem, game, [_card()])
    from output_feed.publisher import FEED_STATE_KEY
    mem.system.set_system_state(
        FEED_STATE_KEY, build_feed(mem, board={"as_of": 1.0, "games": []},
                                   now_fn=lambda: 123.0))
    mem.close()


def test_feed_endpoint_serves_the_snapshot(tmp_path):
    path = str(tmp_path / "mem.sqlite")
    _seed(path)
    client = TestClient(fastapi_app(path))
    r = client.get("/feed")
    assert r.status_code == 200
    body = r.json()
    assert body["feed_version"] == 1
    assert "disclaimer" in body


def test_game_angles_endpoint_reveals_by_game_pk(tmp_path):
    path = str(tmp_path / "mem.sqlite")
    _seed(path)
    client = TestClient(fastapi_app(path))
    r = client.get("/games/776541/angles")
    assert r.status_code == 200
    body = r.json()
    assert body["game_pk"] == 776541
    assert body["angles"][0]["player"] == "Aaron Judge"
    assert body["angles"][0]["market_verdict"] == "+EV"
    assert body["angles"][0]["reasons"] == ["a reason"]   # round-tripped from JSON
    assert "disclaimer" in body
    # An unknown game is a 404, not an empty 200.
    assert client.get("/games/999999/angles").status_code == 404


def test_health_reports_freshness(tmp_path):
    path = str(tmp_path / "mem.sqlite")
    _seed(path)
    client = TestClient(fastapi_app(path))
    body = client.get("/health").json()
    assert body["ok"] is True and body["feed_version"] == 1
    assert body["generated_at"] == 123.0


def test_read_store_is_read_only(tmp_path):
    # The store's connection is mode=ro — a write must fail, proving the public
    # surface physically cannot mutate engine state.
    path = str(tmp_path / "mem.sqlite")
    _seed(path)
    store = FeedReadStore(path)
    assert store.snapshot()["feed_version"] == 1
    import sqlite3
    with store._ro() as conn:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("INSERT INTO output_feed_angles (feed_version, player, "
                         "market_type, side, published_at) VALUES (1,'x','y','YES','t')")


def test_feed_store_empty_db_returns_valid_v1(tmp_path):
    # A fresh engine that hasn't published yet still yields a valid, empty feed.
    path = str(tmp_path / "fresh.sqlite")
    MarketMemory(path).close()            # migrate, publish nothing
    snap = FeedReadStore(path).snapshot()
    assert snap["feed_version"] == 1 and snap["angles"] == []


def fastapi_app(path):
    from output_feed import create_app
    return create_app(path)
