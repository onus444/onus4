"""The /system-summary page — System Summary export (Sprint 12 §B).

Renders a single, copy-pasteable text snapshot of the bot's state for sharing
with a collaborator (including Claude). A thin controller: it calls the
``system_summary`` generator (pure composition over existing readers) and renders
the text in a ``<pre>`` block with a copy button and a content-hash footer. Built
fresh on every request — never cached — so a refresh captures the current state.
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from dashboard.data import memory_reader as mem
from dashboard.data import system_summary as summary
from dashboard.routes import _common as ctx

router = APIRouter()


@router.get("/system-summary")
def system_summary(request: Request):
    c = ctx.cfg(request)
    snapshot = mem.get_system_state(c.memory_path) or {}
    result = summary.build_summary(c.memory_path, c.ledger_path,
                                   snapshot=snapshot)
    return ctx.render(request, "system_summary.html", {
        "page": "system_summary",
        "summary_text": result["text"],
        "summary_hash": result["hash"],
    })
