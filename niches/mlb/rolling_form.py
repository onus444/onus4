"""Recent-form rates for rolling-window blending.

Single responsibility: pull the last N batter games / pitcher starts from the
Stats API game log and produce ``rolling_*`` rates the models blend with season
baselines via ``blend_rate()``.
"""

from __future__ import annotations

import logging

from config import cfg_get

log = logging.getLogger(__name__)


def rolling_form_patch(meta: dict, context: dict) -> dict:
    """Patch with ``rolling_hr_rate``, ``rolling_hit_rate``, ``rolling_tb_rate``,
    or ``rolling_k9`` — the prop's recent-form signal."""
    market_type = meta.get("market_type")
    if market_type == "player_strikeouts":
        return _pitcher_patch(meta, context)
    if market_type in ("player_home_run", "player_hits", "player_total_bases"):
        return _batter_patch(meta, context)
    return {}


def blend_rate(season_rate: float, rolling_rate: float | None,
               weight: float) -> float:
    """Shrink season rate toward rolling when rolling exists."""
    if rolling_rate is None or weight <= 0:
        return season_rate
    w = max(0.0, min(1.0, weight))
    return (1.0 - w) * float(season_rate) + w * float(rolling_rate)


# ------------------------------------------------------------------ internals
def _pitcher_patch(meta: dict, context: dict) -> dict:
    pid = meta.get("subject_player_id")
    api = context.get("mlb_stats_api")
    if not pid or api is None:
        return {}
    n = cfg_get(context.get("config"), "mlb_pitcher_rolling_starts", 5)
    try:
        starts = api.get_pitcher_recent_starts(int(pid), limit=n)
    except Exception as exc:  # noqa: BLE001
        log.info("mlb rolling: pitcher starts failed: %s", exc)
        return {}
    k9_roll = _rolling_k9(starts)
    if k9_roll is None:
        return {}
    return {
        "rolling_k9": round(k9_roll, 3),
        "rolling_starts_sample": len(starts),
    }


def _batter_patch(meta: dict, context: dict) -> dict:
    pid = meta.get("subject_player_id")
    api = context.get("mlb_stats_api")
    if not pid or api is None:
        return {}
    n = cfg_get(context.get("config"), "mlb_batter_rolling_games", 15)
    try:
        games = api.get_batter_recent_games(int(pid), limit=n)
    except Exception as exc:  # noqa: BLE001
        log.info("mlb rolling: batter games failed: %s", exc)
        return {}
    hr_r, hit_r, tb_r = _rolling_batter_rates(games)
    if hr_r is None and hit_r is None and tb_r is None:
        return {}
    patch: dict = {"rolling_games_sample": len(games)}
    if hr_r is not None:
        patch["rolling_hr_rate"] = round(hr_r, 5)
    if hit_r is not None:
        patch["rolling_hit_rate"] = round(hit_r, 5)
    if tb_r is not None:
        patch["rolling_tb_rate"] = round(tb_r, 5)
    return patch


def _rolling_k9(starts: list[dict]) -> float | None:
    ks = ip_total = 0.0
    for s in starts:
        ip = s.get("ip")
        k = s.get("strikeouts")
        if ip and k is not None:
            ip_total += float(ip)
            ks += float(k)
    if ip_total <= 0:
        return None
    return ks * 9.0 / ip_total


def _rolling_batter_rates(games: list[dict]):
    """``(hr_rate, hit_rate, tb_rate)`` per PA over the window — recent power
    (total bases) alongside recent HR and hit rates. ``tb_rate`` is None when no
    game in the window carried a total-bases figure (older cached rows)."""
    pa = hr = hits = tb = 0
    saw_tb = False
    for g in games:
        pa += int(g.get("pa") or 0)
        hr += int(g.get("hr") or 0)
        hits += int(g.get("h") or 0)
        if g.get("tb") is not None:
            tb += int(g.get("tb") or 0)
            saw_tb = True
    if pa <= 0:
        return None, None, None
    return hr / pa, hits / pa, (tb / pa if saw_tb else None)
