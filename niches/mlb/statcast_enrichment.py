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
_LEAGUE_HARD_HIT = 0.40  # league hard-hit% (95+ mph) — the HR power secondary


def statcast_patch(meta: dict, context: dict) -> dict:
    """``statcast_*_factor`` fields for the active prop type, or ``{}``. Resolves
    the right profile once, then delegates the per-prop factor assembly to that
    prop's own builder — so each market's Statcast translation stays isolated."""
    market_type = meta.get("market_type")
    src = context.get("pybaseball_source")
    if src is None:
        return {}
    name = meta.get("subject_player_name") or meta.get("subject_player")
    if market_type == "player_strikeouts":
        prof = _pitcher_profile(src, name) or {}
        # Savant's expected-stats board carries no whiff%, so recover it from the
        # pitch arsenal (usage-weighted) — this restores the K Statcast factor that
        # the blocked FanGraphs CSW used to provide.
        whiff = _arsenal_whiff(src, name)
        if whiff is not None:
            prof = {**prof, "whiff_pct": whiff}
        return _k_statcast(prof) if prof else {}
    build = _BATTER_BUILDERS.get(market_type)
    if build is None:
        return {}
    prof = _batter_profile(src, name)
    return build(prof) if prof else {}


# Each prop's Statcast translation, one isolated builder per market type. The
# signal is chosen for what it predicts: barrel% drives HR, xBA drives hits,
# xSLG (expected total bases per AB) drives total bases.
def _k_statcast(prof: dict) -> dict:
    return {
        "statcast_csw_pct": prof.get("csw_pct"),
        "statcast_whiff_pct": prof.get("whiff_pct"),
        "statcast_k_factor": round(_pitcher_k_factor(prof), 3),
    }


def _hr_statcast(prof: dict) -> dict:
    return {
        "statcast_barrel_pct": prof.get("barrel_pct"),
        "statcast_hard_hit_pct": prof.get("hard_hit_pct"),
        "statcast_xwoba": prof.get("xwoba"),
        "statcast_hr_factor": round(_batter_hr_factor(prof), 3),
    }


def _hits_statcast(prof: dict) -> dict:
    return {
        "statcast_xba": prof.get("xba"),
        "statcast_xwoba": prof.get("xwoba"),
        "statcast_hits_factor": round(_batter_hits_factor(prof), 3),
    }


def _tb_statcast(prof: dict) -> dict:
    return {
        "statcast_xslg": prof.get("xslg"),
        "statcast_iso": prof.get("iso"),
        "statcast_tb_factor": round(_batter_tb_factor(prof), 3),
    }


_BATTER_BUILDERS = {
    "player_home_run": _hr_statcast,
    "player_hits": _hits_statcast,
    "player_total_bases": _tb_statcast,
}


def _batter_profile(src, name: str) -> dict:
    if not hasattr(src, "get_batter_statcast_profile"):
        return {}
    try:
        return src.get_batter_statcast_profile(name) or {}
    except Exception as exc:  # noqa: BLE001
        log.info("mlb statcast: batter profile failed: %s", exc)
        return {}


def _arsenal_whiff(src, name: str):
    """A pitcher's overall whiff rate, usage-weighted across his arsenal, from
    Baseball Savant — or None when unavailable. The K-prop's restored swing-and-
    miss signal."""
    if not hasattr(src, "get_pitcher_arsenal"):
        return None
    try:
        arsenal = src.get_pitcher_arsenal(name) or {}
    except Exception as exc:  # noqa: BLE001
        log.info("mlb statcast: arsenal whiff failed for %s: %s", name, exc)
        return None
    num = den = 0.0
    for pitch in arsenal.values():
        usage, whiff = pitch.get("usage"), pitch.get("whiff_pct")
        if usage and whiff is not None:
            num += float(usage) * float(whiff)
            den += float(usage)
    return round(num / den, 4) if den > 0 else None


def _pitcher_profile(src, name: str) -> dict:
    if not hasattr(src, "get_pitcher_statcast_profile"):
        return {}
    try:
        return src.get_pitcher_statcast_profile(name) or {}
    except Exception as exc:  # noqa: BLE001
        log.info("mlb statcast: pitcher profile failed: %s", exc)
        return {}


def _batter_hr_factor(prof: dict) -> float:
    """Barrel rate is the dominant HR signal; hard-hit% sharpens it (a hitter who
    barrels AND hammers the ball is the truest power threat). Falls back to xwOBA,
    then neutral, when the barrel profile is unavailable."""
    barrel = prof.get("barrel_pct")
    if barrel is not None:
        factor = float(barrel) / _LEAGUE_BARREL
        hard = prof.get("hard_hit_pct")
        if hard is not None:
            factor = 0.8 * factor + 0.2 * (float(hard) / _LEAGUE_HARD_HIT)
        return max(0.75, min(1.35, factor))
    xw = prof.get("xwoba")
    if xw is None:
        return 1.0
    return max(0.75, min(1.35, float(xw) / _LEAGUE_XWOBA))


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
