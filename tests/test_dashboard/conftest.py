"""Fixtures for the dashboard tests.

We seed real memory + ledger SQLite files (migrations run, WAL on) with a small
but representative scenario, then hand routes a Starlette TestClient pointed at
them. The ledger rows are inserted directly (the dashboard only ever reads them)
so the tests stay focused on the read/render path.
"""

from __future__ import annotations

import sqlite3
import time

import pytest

from discovery.market_discovery import DiscoveredMarket
from store.ledger import Ledger
from store.market_memory import MarketMemory


def _dm(market_id, niche="chess", title="Carlsen wins Titled Tuesday",
        meta=None):
    return DiscoveredMarket(
        market_id=market_id, event_ticker="E1", series_ticker="KXCHESS",
        title=title, niche=niche, closes_at="2026-06-20T22:00:00Z",
        yes_bid=0.48, yes_ask=0.52, volume=12000,
        metadata=meta or {"player_a": "Carlsen", "market_type": "tournament_winner"})


def seed_memory(path: str) -> None:
    mem = MarketMemory(path)
    # An open, followed market with a prediction (Watching/Followed tabs).
    mem.upsert_market(_dm("KXC-1"))
    mem.mark_following("KXC-1", "chess", "predicted this cycle")
    mem.record_prediction("KXC-1", "chess", {
        "model_prob": 0.42, "ai_adjusted_prob": 0.46, "implied_prob": 0.50,
        "net_edge": -0.012, "decision": "PASS", "pass_reason": "no edge"})
    mem.record_prediction("KXC-1", "chess", {
        "model_prob": 0.44, "ai_adjusted_prob": 0.47, "implied_prob": 0.49,
        "net_edge": -0.008, "decision": "PASS", "pass_reason": "no edge"})

    # A settled market + per-model calibration points (Settled tab + calibration).
    mem.upsert_market(_dm("KXC-2", title="Nakamura wins TT",
                          meta={"player_a": "Nakamura",
                                "market_type": "tournament_winner"}))
    mem.settle_market("KXC-2", outcome_yes=True)
    for i, (prob, out) in enumerate([(0.6, True), (0.55, True), (0.3, False),
                                     (0.7, True), (0.4, False), (0.65, True)]):
        mem.record_outcome_for_calibration(
            market_id=f"KXC-S{i}", niche="chess",
            model_name="chess_tournament_winner_v2",
            market_type="tournament_winner", predicted_prob=prob,
            ai_adjusted_prob=prob + 0.02, outcome_yes=out,
            subjects=["Nakamura"] if i % 2 == 0 else ["Carlsen"])

    # A pending data request (AI wishlist) and a capability.
    mem.record_pending_data_request("KXC-1", "fide_blitz_api",
                                    "FIDE blitz ratings by time control",
                                    niche="chess")
    mem.mark_capability_added("chess_player_resolver", "chess")
    mem.set_player_handle("Carlsen", handle="MagnusCarlsen", platform="chesscom",
                          blitz_rating=3200)

    # Sprint 10 §A: a committed decision on the open market (Decisions panel) and
    # a resolved decision on the settled market (Settled tab + /track-record).
    mem.record_decision(
        market_id="KXC-1", niche="chess", direction="YES", probability=0.46,
        confidence=0.30, quant_prob=0.42, quant_model="chess_tournament_winner_v2",
        evidence_used=["Carlsen blitz 3200", "underpriced in TT markets"])
    mem.record_decision(
        market_id="KXC-2", niche="chess", direction="YES", probability=0.62,
        confidence=0.40, quant_prob=0.60, quant_model="chess_tournament_winner_v2",
        ai_reasoning="Nakamura dominant in this field",
        evidence_used=["Nakamura blitz 3300"])
    mem.resolve_decisions("KXC-2", outcome_yes=True)

    # Sprint 10 §C3: web searches recorded for the open market (Searches panel).
    mem.record_web_search_call("KXC-1", "chess", "Titled Tuesday Carlsen 2026",
                               "event_registration", cache_hit=False,
                               snippet="Carlsen registered for the event")
    mem.record_web_search_call("KXC-1", "chess", "Titled Tuesday Carlsen 2026",
                               "event_registration", cache_hit=True,
                               snippet="Carlsen registered for the event")
    mem.close()


def seed_ledger(path: str) -> None:
    Ledger(path).close()                      # run migrations / set WAL
    now = time.time()
    conn = sqlite3.connect(path)
    # A ledger prediction + AI adjustment on KXC-1 (AI history / reasoning).
    conn.execute(
        "INSERT INTO predictions (prediction_id, niche, market_id, venue, "
        "quant_prob, final_prob, confidence, model_name, features_json, "
        "rationale, data_as_of, created_at) VALUES "
        "('p1','chess','KXC-1','paper',0.42,0.46,0.55,"
        "'chess_tournament_winner_v2','{}','quant baseline',?,?)",
        (now, now))
    conn.execute(
        "INSERT INTO ai_adjustments (prediction_id, requested_prob, applied_prob, "
        "vetoed, clamped, confidence, rationale, data_requests, model, error, "
        "created_at) VALUES ('p1',0.47,0.46,0,1,0.6,"
        "'Carlsen underpriced in TT markets',1,'claude-opus-4-8','',?)", (now,))
    # A winning YES bet on KXC-2 → intent/order/fill/outcome (P&L + settlements).
    conn.execute(
        "INSERT INTO bet_intents (intent_id, prediction_id, niche, market_id, "
        "venue, side, order_type, limit_price, contracts, stake_usd, model_prob, "
        "market_implied_prob, expected_edge, fee_per_contract, guardian_approved, "
        "guardian_reason, created_at) VALUES ('i1','p2','chess','KXC-2','paper',"
        "'yes','limit',0.40,10,4.0,0.6,0.4,0.18,0.02,1,'',?)", (now - 100,))
    conn.execute(
        "INSERT INTO orders (order_id, intent_id, market_id, venue, side, "
        "order_type, quantity, limit_price, status, filled_quantity, created_at) "
        "VALUES ('o1','i1','KXC-2','paper','yes','limit',10,0.40,'filled',10,?)",
        (now - 90,))
    conn.execute(
        "INSERT INTO fills (fill_id, order_id, market_id, venue, side, quantity, "
        "price, fee, is_maker, filled_at) VALUES "
        "('f1','o1','KXC-2','paper','yes',10,0.40,0.20,1,?)", (now - 80,))
    conn.execute(
        "INSERT INTO predictions (prediction_id, niche, market_id, venue, "
        "quant_prob, final_prob, confidence, model_name, features_json, "
        "rationale, data_as_of, created_at) VALUES "
        "('p2','chess','KXC-2','paper',0.6,0.62,0.7,"
        "'chess_tournament_winner_v2','{}','',?,?)", (now - 100, now - 100))
    conn.execute("INSERT INTO outcomes (market_id, venue, outcome_yes, "
                 "settled_at) VALUES ('KXC-2','paper',1,?)", (now - 10,))
    conn.execute("INSERT INTO guardian_events (event_type, detail_json, "
                 "created_at) VALUES ('circuit_breaker_reset','{}',?)", (now,))
    conn.commit()
    conn.close()


@pytest.fixture
def dbs(tmp_path):
    mem = str(tmp_path / "memory.sqlite")
    led = str(tmp_path / "ledger.sqlite")
    seed_memory(mem)
    seed_ledger(led)
    return {"memory_path": mem, "ledger_path": led}


@pytest.fixture
def client(dbs):
    from starlette.testclient import TestClient

    from dashboard.app import create_app
    from dashboard.config import DashboardConfig
    cfg = DashboardConfig(memory_path=dbs["memory_path"],
                          ledger_path=dbs["ledger_path"])
    return TestClient(create_app(cfg))


@pytest.fixture
def orch(config, tmp_path):
    """A real Orchestrator wired to tmp DBs, AI + Discord off — for the
    command-handler and pause tests."""
    from core.orchestrator import Orchestrator
    config.ledger_path = str(tmp_path / "o_ledger.sqlite")
    config.memory_path = str(tmp_path / "o_memory.sqlite")
    config.kill_switch_file = str(tmp_path / ".k")
    config.ai_enabled = False
    config.discord_enabled = False
    return Orchestrator(config)
