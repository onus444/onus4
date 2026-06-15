"""Niche detail — Watching / Followed / Settled tabs over one niche's markets."""

from __future__ import annotations

from fastapi import APIRouter, Request

from dashboard.data import calibration_reader as cal
from dashboard.data import ledger_reader as led
from dashboard.data import memory_reader as mem
from dashboard.formatting import kalshi_market_url
from dashboard.routes import _common as ctx

router = APIRouter()


def _niche_payload(request: Request, name: str) -> dict:
    c = ctx.cfg(request)
    watching = mem.get_active_predictions(c.memory_path, name, status="all")
    # Sprint 11: attach each market's standing decision (its current
    # authoritative call) so the Followed tab can show a DECISION column.
    standing = mem.get_standing_decisions_by_market(c.memory_path, name)
    for row in watching:
        row["standing_decision"] = standing.get(row.get("market_id"))
    followed = [m for m in watching if m.get("following")]
    settled = mem.get_settled_markets(c.memory_path, name, limit=60)
    # Sprint 10 §A: the Settled tab also shows the bot's resolved decisions —
    # its definitive calls with outcome correctness and Brier contribution.
    settled_decisions = mem.get_settled_decisions(c.memory_path, name, limit=100)
    brier = cal.get_niche_brier(c.memory_path, name)
    settlements = {s["market_id"]: s
                   for s in led.get_recent_settlements(c.ledger_path, niche=name,
                                                       limit=200)}
    # Enrich settled rows with realized P&L from the ledger.
    for row in settled:
        s = settlements.get(row["market_id"])
        row["pnl"] = s["pnl"] if s else None
    # Compute the Kalshi market URL for every row so each table can offer a
    # direct external link (cheap; dashboard-only convenience).
    for row in (*watching, *settled):
        row["kalshi_url"] = kalshi_market_url(
            row.get("market_id"), row.get("series_ticker"),
            row.get("event_ticker"))
    return {
        "page": "niche", "niche": name,
        "watching": watching, "followed": followed, "settled": settled,
        "settled_decisions": settled_decisions,
        "brier": brier,
    }


@router.get("/niche/{name}")
def niche_detail(request: Request, name: str):
    return ctx.render(request, "niche.html", _niche_payload(request, name))
