"""MLB live board — today's games (live / about to start / final) and the player
props the system identified for them. A read-only window onto the board the niche
publishes to system_state each scan; the page polls the fragment via HTMX so a
game flips to LIVE without a manual refresh.
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from dashboard.data import mlb_history_reader as hist
from dashboard.data import mlb_live_reader as live
from dashboard.routes import _common as ctx

router = APIRouter()


@router.get("/mlb/live")
def mlb_live_page(request: Request):
    c = ctx.cfg(request)
    return ctx.render(request, "mlb_live.html", {
        "page": "mlb_live",
        "board": live.get_live_board(c.memory_path, c.ledger_path),
    })


@router.get("/mlb/live/board")
def mlb_live_board_fragment(request: Request):
    """The polled board body (HTMX swaps this into the page every ~30s)."""
    c = ctx.cfg(request)
    return ctx.render(request, "components/mlb_games_board.html", {
        "board": live.get_live_board(c.memory_path, c.ledger_path),
    })


@router.get("/mlb/history")
def mlb_history_page(request: Request):
    """The angle report card: pick a past day and see which angles came true."""
    c = ctx.cfg(request)
    dates = hist.available_dates(c.memory_path)
    selected = request.query_params.get("date") or (dates[0] if dates else None)
    return ctx.render(request, "mlb_history.html", {
        "page": "mlb_history",
        "dates": dates,
        "selected": selected,
        "report": hist.angle_report(c.memory_path, selected),
        "data_gaps": hist.data_gap_summary(c.memory_path),
    })
