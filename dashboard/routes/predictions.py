"""Prediction detail — the full drill-down on a single market."""

from __future__ import annotations

from fastapi import APIRouter, Request

from dashboard.data import ledger_reader as led
from dashboard.data import memory_reader as mem
from dashboard.formatting import kalshi_market_url
from dashboard.routes import _common as ctx

router = APIRouter()


@router.get("/predictions/{market_id}")
def prediction_detail(request: Request, market_id: str):
    c = ctx.cfg(request)
    detail = mem.get_prediction_detail(c.memory_path, market_id)
    ledger_pred = led.get_latest_prediction(c.ledger_path, market_id)
    intent = led.get_bet_intent(c.ledger_path, market_id)
    ai_history = led.get_market_ai_history(c.ledger_path, market_id)

    market = detail.get("market") if detail else None
    kalshi_url = None
    subjects: list[dict] = []
    settlement = None
    if market:
        kalshi_url = kalshi_market_url(
            market.get("market_id") or market_id,
            market.get("series_ticker"), market.get("event_ticker"))
        for s in (market.get("subject_a"), market.get("subject_b")):
            if s:
                hist = mem.get_subject_history(c.memory_path, market["niche"],
                                               s, limit=20)
                wins = sum(1 for h in hist if h.get("outcome_yes"))
                subjects.append({
                    "name": s,
                    "handle": mem.get_player_handle(c.memory_path, s),
                    "history": hist,
                    "win_rate": (wins / len(hist)) if hist else None,
                })
        if market.get("settled"):
            settlement = {
                "outcome_yes": market.get("outcome_yes"),
                "pnl": led.realized_pnl(c.ledger_path, market_id=market_id),
            }

    decisions = mem.get_decisions_for_market(c.memory_path, market_id)
    # The standing decision (Sprint 11): the bot's current authoritative call,
    # rendered prominently at the top of the page. Newest committed snapshot.
    standing_decision = decisions[0] if decisions else None
    searches = mem.get_web_searches_for_market(c.memory_path, market_id)

    return ctx.render(request, "prediction_detail.html", {
        "page": "predictions",
        "market_id": market_id,
        "detail": detail,
        "market": market,
        "kalshi_url": kalshi_url,
        "ledger_pred": ledger_pred,
        "intent": intent,
        "ai_history": ai_history,
        "history": detail.get("prediction_history", []) if detail else [],
        "data_wishlist": detail.get("data_wishlist", []) if detail else [],
        "subjects": subjects,
        "settlement": settlement,
        "decisions": decisions,
        "standing_decision": standing_decision,
        "searches": searches,
    })
