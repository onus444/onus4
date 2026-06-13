"""Calibration — 'is the bot learning?' Per-model rolling Brier + calibration
scatter, plus best/worst-calibrated subject leaderboards."""

from __future__ import annotations

from fastapi import APIRouter, Request

from dashboard.data import calibration_reader as cal
from dashboard.routes import _common as ctx

router = APIRouter()


@router.get("/calibration")
def calibration_page(request: Request):
    c = ctx.cfg(request)
    combos = cal.get_model_combos(c.memory_path, min_samples=5)
    models = []
    for combo in combos:
        n, m, mt = combo["niche"], combo["model_name"], combo["market_type"]
        models.append({
            **cal.get_model_summary(c.memory_path, n, m, mt),
            "rolling": cal.get_rolling_brier(c.memory_path, n, m, mt),
            "scatter": cal.get_calibration_plot_data(c.memory_path, n, m, mt),
        })

    niches = ctx.niche_names(c)
    leaderboards = []
    for niche in niches:
        best = cal.get_subject_calibration_leaderboard(
            c.memory_path, niche, best=True, limit=10)
        worst = cal.get_subject_calibration_leaderboard(
            c.memory_path, niche, best=False, limit=10)
        if best or worst:
            leaderboards.append({"niche": niche, "best": best, "worst": worst})

    return ctx.render(request, "calibration.html", {
        "page": "calibration",
        "models": models, "leaderboards": leaderboards,
    })
