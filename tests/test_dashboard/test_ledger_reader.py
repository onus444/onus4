"""Ledger read views: P&L math, recent bets/fills, settlements, AI history."""

from dashboard.data import ledger_reader as lr


def test_realized_pnl_matches_formula(dbs):
    # YES fill: 10 @ 0.40, fee 0.20, outcome YES → 10*(1-0.40) - 0.20 = 5.80.
    assert lr.realized_pnl(dbs["ledger_path"]) == 5.80
    assert lr.realized_pnl(dbs["ledger_path"], market_id="KXC-2") == 5.80
    assert lr.realized_pnl(dbs["ledger_path"], niche="chess") == 5.80


def test_pnl_today_and_week(dbs):
    assert lr.get_pnl_week(dbs["ledger_path"]) == 5.80
    # The fill is ~80s ago, so it's also "today".
    assert lr.get_pnl_today(dbs["ledger_path"]) == 5.80


def test_recent_bets_and_fills(dbs):
    bets = lr.get_recent_bets(dbs["ledger_path"])
    assert bets and bets[0]["market_id"] == "KXC-2"
    assert bets[0]["side"] == "yes" and bets[0]["stake_usd"] == 4.0
    fills = lr.get_recent_fills(dbs["ledger_path"])
    assert fills[0]["is_maker"] is True and fills[0]["price"] == 0.40


def test_recent_settlements(dbs):
    s = lr.get_recent_settlements(dbs["ledger_path"], niche="chess")
    assert s and s[0]["market_id"] == "KXC-2"
    assert s[0]["outcome_yes"] is True
    assert s[0]["correct"] is True          # final_prob 0.62 ≥ 0.5, outcome YES
    assert s[0]["pnl"] == 5.80


def test_latest_prediction_and_ai_history(dbs):
    pred = lr.get_latest_prediction(dbs["ledger_path"], "KXC-1")
    assert pred["quant_prob"] == 0.42 and pred["ai_rationale"].startswith("Carlsen")
    hist = lr.get_market_ai_history(dbs["ledger_path"], "KXC-1")
    assert len(hist) == 1 and hist[0]["clamped"] == 1


def test_ai_call_history_helped_and_filter(dbs):
    calls = lr.get_ai_call_history(dbs["ledger_path"])
    assert calls and calls[0]["market_id"] == "KXC-1"
    # KXC-1 is unsettled → effect "open"; delta = 0.46 - 0.42.
    c = calls[0]
    assert abs(c["delta"] - 0.04) < 1e-9
    assert c["settled"] is False
    # Niche filter.
    assert lr.get_ai_call_history(dbs["ledger_path"], {"niche": "cs2"}) == []


def test_bet_intent_and_models_and_cost(dbs):
    intent = lr.get_bet_intent(dbs["ledger_path"], "KXC-2")
    assert intent["contracts"] == 10 and intent["guardian_approved"] == 1
    assert "chess_tournament_winner_v2" in lr.get_niche_models(dbs["ledger_path"], "chess")
    cost = lr.get_ai_weekly_cost(dbs["ledger_path"])
    assert cost["calls"] >= 1 and cost["est_cost_usd"] >= 0.0
