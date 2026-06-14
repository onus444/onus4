"""Track record — "how good is this bot at its job?" (Sprint 10 §A).

The summary view over the bot's definitive, resolved decisions: per niche per
model — decisions made, win rate, average Brier, a rolling-Brier trend, and the
best/worst calls (worst expandable to the evidence the bot reasoned from). Reads
only the store (via memory_reader) and core time formatting — no engine, niche,
or reporting imports.
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from dashboard.data import memory_reader as mem
from dashboard.routes import _common as ctx

router = APIRouter()


@router.get("/track-record")
def track_record(request: Request):
    c = ctx.cfg(request)
    groups = mem.get_track_record(c.memory_path)
    resolved_total = sum(g["resolved"] for g in groups)
    return ctx.render(request, "track_record.html", {
        "page": "track_record",
        "groups": groups,
        "resolved_total": resolved_total,
    })
