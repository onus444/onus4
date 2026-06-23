"""Statcast / expected-stat multipliers for prop quant models.

Single responsibility: translate pybaseball Statcast/FanGraphs expected profiles
into simple multipliers the Poisson models apply to season rates (barrel% → HR,
CSW% → K, xwOBA → hits). Pure math on fetched dicts — no prediction logic.
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)

_LEAGUE_BARREL = 0.085
_LEAGUE_CSW = 0.28
_LEAGUE_XWOBA = 0.320
_LEAGUE_WHIFF = 0.11   # league SwStr% — the K-prop secondary signal
_LEAGUE_XBA = 0.245    # league expected batting average — the hits anchor
_LEAGUE_XSLG = 0.400   # league expected slugging — the total-bases anchor


def statcast_patch(meta: dict, context: dict) -> dict:
    """``statcast_*_factor`` fields for the active prop type, or ``{}``."""
    market_type = meta.get("market_type")
    src = context.get("pybaseball_source")
    if src is None:
        return {}
    if market_type == "player_strikeouts":
        name = meta.get("subject_player_name") or meta.get("subject_player")
        prof = _pitcher_profile(src, name)
        if not prof:
            return {}
        factor = _pitcher_k_factor(prof)
        return {
            "statcast_csw_pct": prof.get("csw_pct"),
            "statcast_whiff_pct": prof.get("whiff_pct"),
            "statcast_k_factor": round(factor, 3),
        }
    if market_type == "player_home_run":
        name = meta.get("subject_player_name") or meta.get("subject_player")
        prof = _batter_profile(src, name)
        if not prof:
            return {}
        return {
            "statcast_barrel_pct": prof.get("barrel_pct"),
            "statcast_xwoba": prof.get("xwoba"),
            "statcast_hr_factor": round(_batter_hr_factor(prof), 3),
        }
    if market_type == "player_hits":
        name = meta.get("subject_player_name") or meta.get("subject_player")
        prof = _batter_profile(src, name)
        if not prof:
            return {}
        return {
            "statcast_xba": prof.get("xba"),
            "statcast_xwoba": prof.get("xwoba"),
            "statcast_hits_factor": round(_batter_hits_factor(prof), 3),
        }
    if market_type == "player_total_bases":
        name = meta.get("subject_player_name") or meta.get("subject_player")
        prof = _batter_profile(src, name)
        if not prof:
            return {}
        return {
            "statcast_xslg": prof.get("xslg"),
            "statcast_iso": prof.get("iso"),
            "statcast_tb_factor": round(_batter_tb_factor(prof), 3),
        }
    return {}


def _batter_profile(src, name: str) -> dict:
    if not hasattr(src, "get_batter_statcast_profile"):
        return {}
    try:
        return src.get_batter_statcast_profile(name) or {}
    except Exception as exc:  # noqa: BLE001
        log.info("mlb statcast: batter profile failed: %s", exc)
        return {}


def _pitcher_profile(src, name: str) -> dict:
    if not hasattr(src, "get_pitcher_statcast_profile"):
        return {}
    try:
        return src.get_pitcher_statcast_profile(name) or {}
    except Exception as exc:  # noqa: BLE001
        log.info("mlb statcast: pitcher profile failed: %s", exc)
        return {}


def _batter_hr_factor(prof: dict) -> float:
    barrel = prof.get("barrel_pct")
    if barrel is None:
        xw = prof.get("xwoba")
        if xw is None:
            return 1.0
        return max(0.75, min(1.35, float(xw) / _LEAGUE_XWOBA))
    return max(0.75, min(1.35, float(barrel) / _LEAGUE_BARREL))


def _batter_hits_factor(prof: dict) -> float:
    # xBA is the direct expected-hit signal (expected batting average); fall back
    # to xwOBA only when the expected slash line isn't published for this hitter.
    xba = prof.get("xba")
    if xba is not None:
        return max(0.80, min(1.25, float(xba) / _LEAGUE_XBA))
    xw = prof.get("xwoba")
    if xw is None:
        return 1.0
    return max(0.80, min(1.25, float(xw) / _LEAGUE_XWOBA))


def _batter_tb_factor(prof: dict) -> float:
    """Expected total bases per AB lift: xSLG IS expected slugging (TB/AB), so it
    is the natural multiplier for a total-bases prop. Falls back to ISO-implied
    slugging, then xwOBA, then neutral."""
    xslg = prof.get("xslg")
    if xslg is not None:
        return max(0.75, min(1.35, float(xslg) / _LEAGUE_XSLG))
    iso = prof.get("iso")
    if iso is not None:
        # ISO is extra bases per AB; implied SLG ~ league AVG + ISO.
        return max(0.75, min(1.35, (_LEAGUE_XBA + float(iso)) / _LEAGUE_XSLG))
    xw = prof.get("xwoba")
    if xw is None:
        return 1.0
    return max(0.75, min(1.35, float(xw) / _LEAGUE_XWOBA))


def _pitcher_k_factor(prof: dict) -> float:
    csw = prof.get("csw_pct")
    if csw is not None:
        return max(0.85, min(1.20, float(csw) / _LEAGUE_CSW))
    # Fall back to SwStr% (whiff) — more directly K-predictive than overall K%,
    # and previously fetched-but-unused here. Then K% as a last resort.
    whiff = prof.get("whiff_pct")
    if whiff is not None:
        return max(0.85, min(1.20, float(whiff) / _LEAGUE_WHIFF))
    k = prof.get("k_pct")
    if k is None:
        return 1.0
    return max(0.85, min(1.20, float(k) / 0.22))
