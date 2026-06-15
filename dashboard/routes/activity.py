"""The /activity page — Live Activity (Sprint 12 §A).

What the bot is doing RIGHT NOW, organized by recency: NOW (current phase),
PAST 5 MINUTES (event stream), PAST HOUR + PAST 24 HOURS (rollups). A thin
controller: it reads the activity_reader (the only multi-table joiner) and the
system-state snapshot, shapes a small context, and renders. HTMX polls the
fragment endpoints so only the affected sections refresh, never the full page.
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from dashboard.data import activity_reader as act
from dashboard.data import memory_reader as mem
from dashboard.routes import _common as ctx

router = APIRouter()

# Poll cadences (seconds): live = Section 1+2, hour = Section 3, day = Section 4.
LIVE_REFRESH = 5
HOUR_REFRESH = 60
DAY_REFRESH = 300


def _live_ctx(request) -> dict:
    c = ctx.cfg(request)
    return {
        "phase": act.get_current_phase(c.memory_path),
        "events": act.get_recent_events(c.memory_path, c.ledger_path,
                                        since_minutes=5),
        "live_refresh": LIVE_REFRESH,
    }


def _rollup_ctx(request, window_hours: int):
    c = ctx.cfg(request)
    snapshot = mem.get_system_state(c.memory_path) or {}
    return act.get_rollup(c.memory_path, c.ledger_path,
                          window_hours=window_hours, snapshot=snapshot)


@router.get("/activity")
def activity_index(request: Request):
    return ctx.render(request, "activity.html", {
        "page": "activity",
        **_live_ctx(request),
        "rollup_hour": _rollup_ctx(request, 1),
        "rollup_day": _rollup_ctx(request, 24),
        "hour_refresh": HOUR_REFRESH,
        "day_refresh": DAY_REFRESH,
    })


@router.get("/activity/live")
def activity_live(request: Request):
    """Sections 1 + 2 fragment (polled every 5s)."""
    return ctx.render(request, "components/activity_now.html", _live_ctx(request))


@router.get("/activity/rollup/hour")
def activity_rollup_hour(request: Request):
    """Section 3 fragment (polled every 60s)."""
    return ctx.render(request, "components/activity_rollup.html", {
        "rollup": _rollup_ctx(request, 1),
        "title": "PAST HOUR",
        "frag_id": "rollup-hour",
        "refresh": HOUR_REFRESH,
        "endpoint": "/activity/rollup/hour",
    })


@router.get("/activity/rollup/day")
def activity_rollup_day(request: Request):
    """Section 4 fragment (polled every 5 minutes)."""
    return ctx.render(request, "components/activity_rollup.html", {
        "rollup": _rollup_ctx(request, 24),
        "title": "PAST 24 HOURS",
        "frag_id": "rollup-day",
        "refresh": DAY_REFRESH,
        "endpoint": "/activity/rollup/day",
    })
