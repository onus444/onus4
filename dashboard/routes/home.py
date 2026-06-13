"""Home — system status: hero bar, niche cards, recent-activity ticker."""

from __future__ import annotations

from fastapi import APIRouter, Request

from dashboard.routes import _common as ctx

router = APIRouter()


@router.get("/")
def home(request: Request):
    c = ctx.cfg(request)
    cards = [ctx.build_niche_card(request, n) for n in ctx.niche_names(c)]
    return ctx.render(request, "home.html", {
        "page": "home",
        "hero": ctx.build_hero(request),
        "cards": cards,
        "activity": ctx.build_activity(request, limit=10),
    })
