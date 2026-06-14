"""AI activity — the week's AI calls (filterable), the data wishlist, and a
rough cost readout."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Query, Request

from dashboard.data import ledger_reader as led
from dashboard.data import memory_reader as mem
from dashboard.routes import _common as ctx

router = APIRouter()


@router.get("/ai")
def ai_activity(request: Request,
                niche: Optional[str] = Query(None),
                helped: Optional[str] = Query(None),
                conf_min: Optional[float] = Query(None),
                conf_max: Optional[float] = Query(None)):
    c = ctx.cfg(request)
    filters = {"niche": niche, "helped": helped,
               "conf_min": conf_min, "conf_max": conf_max}
    calls = led.get_ai_call_history(c.ledger_path, filters, limit=300)

    snap = mem.get_system_state(c.memory_path) or {}
    budget = snap.get("llm_budget", {}) or {}
    weekly = led.get_ai_weekly_cost(c.ledger_path)

    return ctx.render(request, "ai_activity.html", {
        "page": "ai",
        "calls": calls,
        "filters": filters,
        "niches": ctx.niche_names(c),
        "wishlist": mem.get_data_wishlist_log(c.memory_path, limit=100),
        "capabilities": mem.get_capability_status(c.memory_path),
        "budget": budget,
        "weekly": weekly,
        # Sprint 10 §C4: web-search budget usage so the operator can tune limits.
        "web_search": mem.get_web_search_activity(c.memory_path, hours=24),
    })
