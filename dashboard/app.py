"""FastAPI app construction and route registration.

Wiring only — no prediction or calibration math lives here (that stays in
``store/`` and ``engine/``, neither of which the routes touch beyond the
read-only data layer). The app stashes the ``DashboardConfig`` and the Jinja
environment on ``app.state`` so route modules stay import-light.
"""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from dashboard.config import DashboardConfig
from dashboard.formatting import FILTERS
from dashboard.routes import (activity, ai_activity, api, calibration, control,
                              home, improvements, mlb_live, niches, predictions,
                              startup_audits, system_summary, track_record)

log = logging.getLogger(__name__)

_BASE = Path(__file__).resolve().parent


def create_app(cfg: DashboardConfig | None = None) -> FastAPI:
    cfg = cfg or DashboardConfig.from_env()
    app = FastAPI(title="onus4 dashboard", docs_url=None, redoc_url=None)

    templates = Jinja2Templates(directory=str(_BASE / "templates"))
    templates.env.filters.update(FILTERS)
    # A module-wide flag so every template can show 'PAPER' vs 'LIVE' etc.
    templates.env.globals["onus4"] = {"title": "onus4"}

    app.state.cfg = cfg
    app.state.templates = templates

    app.mount("/static", StaticFiles(directory=str(_BASE / "static")),
              name="static")

    for module in (home, activity, niches, predictions, calibration,
                   ai_activity, improvements, control, track_record,
                   startup_audits, system_summary, mlb_live, api):
        app.include_router(module.router)

    log.info("dashboard: routes registered (memory=%s ledger=%s)",
             cfg.memory_path, cfg.ledger_path)
    return app
