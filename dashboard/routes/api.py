"""/api/* — JSON + HTML-fragment endpoints for HTMX live updates.

Fragments return just the changing slice of a page (the hero, a niche tab, the
activity ticker, command status) so templates can poll cheaply with
``hx-get ... hx-trigger="every Ns"``.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from dashboard.data import commands as cmd
from dashboard.routes import _common as ctx
from dashboard.routes import niches as niches_route

router = APIRouter(prefix="/api")


@router.get("/home/hero")
def home_hero(request: Request):
    return ctx.render(request, "components/hero.html",
                      {"hero": ctx.build_hero(request)})


@router.get("/home/activity")
def home_activity(request: Request):
    return ctx.render(request, "components/activity.html",
                      {"activity": ctx.build_activity(request, limit=10)})


@router.get("/niche/{name}/tab/{tab}")
def niche_tab(request: Request, name: str, tab: str):
    payload = niches_route._niche_payload(request, name)
    mode = tab if tab in ("watching", "followed", "settled") else "followed"
    rows = {"watching": payload["watching"], "followed": payload["followed"],
            "settled": payload["settled"]}[mode]
    return ctx.render(request, "components/niche_table.html",
                      {"rows": rows, "mode": mode,
                       "decisions": payload["settled_decisions"]})


@router.get("/commands")
def recent_commands(request: Request):
    c = ctx.cfg(request)
    return ctx.render(request, "components/command_log.html",
                      {"recent": cmd.get_recent_commands(c.memory_path, limit=15)})


@router.get("/commands/{command_id}")
def command_status(request: Request, command_id: int):
    c = ctx.cfg(request)
    status = cmd.get_command_status(c.memory_path, command_id)
    if status is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return JSONResponse({
        "id": status["id"], "command_type": status["command_type"],
        "status": status["status"], "result_message": status.get("result_message"),
    })
