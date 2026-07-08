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


def test_marketing_run_trigger_requires_key_and_drops_a_signal_file(tmp_path,
                                                                    monkeypatch):
    import os
    from output_feed.signals import marketing_run_trigger_path
    path = str(tmp_path / "mem.sqlite")
    _seed(path)
    monkeypatch.setenv("ONUS4_MEMORY", path)          # trigger lands beside the DB
    from output_feed import create_app
    client = TestClient(create_app(path, api_key="s3cret"))
    # No / wrong key → 401; the feed leaves no note.
    assert client.get("/marketing/run").status_code == 401
    assert client.get("/marketing/run?key=nope").status_code == 401
    assert not os.path.exists(marketing_run_trigger_path(path))
    # Correct key → 200 and the one-shot signal file is written for the scanner.
    r = client.get("/marketing/run?key=s3cret")
    assert r.status_code == 200 and r.json()["ok"] is True
    assert os.path.exists(marketing_run_trigger_path(path))


def fastapi_app(path):
    from output_feed import create_app
    return create_app(path)


# ----------------------------------------------- API-key auth (paywall guard)
def test_api_key_guards_every_route_but_health(tmp_path):
    path = str(tmp_path / "mem.sqlite")
    _seed(path)
    from output_feed import create_app
    client = TestClient(create_app(path, api_key="s3cret"))

    # /health stays open (uptime probes / the proxy).
    assert client.get("/health").status_code == 200
    # Protected routes reject a missing or wrong key …
    for p in ("/feed", "/games/776541/angles", "/games/776541/results"):
        assert client.get(p).status_code == 401
        assert client.get(p, headers={"X-API-Key": "nope"}).status_code == 401
    # … and serve with the right key.
    ok = {"X-API-Key": "s3cret"}
    assert client.get("/feed", headers=ok).status_code == 200
    assert client.get("/games/776541/angles", headers=ok).status_code == 200
    assert client.get("/games/776541/results", headers=ok).status_code == 200


def test_no_key_configured_leaves_everything_open(tmp_path):
    # Local/mock dev: unset key → open app, so `npm run dev` needs no secret.
    path = str(tmp_path / "mem.sqlite")
    _seed(path)
    from output_feed import create_app
    client = TestClient(create_app(path))          # no api_key
    assert client.get("/feed").status_code == 200
    assert client.get("/games/776541/angles").status_code == 200


def test_api_key_read_from_env(tmp_path, monkeypatch):
    path = str(tmp_path / "mem.sqlite")
    _seed(path)
    monkeypatch.setenv("OUTPUT_FEED_API_KEY", "env-key")
    from output_feed import create_app
    client = TestClient(create_app(path))          # picks up the env key
    assert client.get("/feed").status_code == 401
    assert client.get("/feed", headers={"X-API-Key": "env-key"}).status_code == 200
