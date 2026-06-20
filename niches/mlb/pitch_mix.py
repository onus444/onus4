"""Pitch-type (arsenal) matchup multipliers for prop quant models.

Single responsibility: turn a pitcher's pitch-type arsenal (usage-weighted whiff)
into a strikeout multiplier, and — when batter pitch-type data is available — a
hitter's exposure to the opposing arsenal into a small HR/hits nudge. This is the
pitch-MIX layer the researcher prompt always implied but the quant never had:
distinct from the season CSW/barrel aggregates in ``statcast_enrichment`` because
it weights by what the pitcher actually THROWS.

Honest about data: the arsenal pulls are best-effort (``pybaseball`` arsenal
functions vary by version). When the source returns ``{}`` this stamps nothing
and the models price exactly as before — no fabricated pitch-level edge. Pure
math over fetched dicts; never raises.
"""

from __future__ import annotations

import logging

from config import cfg_get
from niches.mlb.labels import PITCHER_PROP_TYPES

log = logging.getLogger(__name__)

# League-average usage-weighted whiff rate on a starter's arsenal (~0.24-0.26).
_LEAGUE_ARSENAL_WHIFF = 0.25
# Clamp the pitch-mix factor so a thin arsenal sample never dominates the price.
_K_LO, _K_HI = 0.88, 1.15
_HR_LO, _HR_HI = 0.90, 1.12


def pitch_mix_patch(meta: dict, context: dict) -> dict:
    """``pitch_mix_*`` factor fields for the active prop type, or ``{}``."""
    if not cfg_get(context.get("config"), "mlb_pitch_mix_enabled", True):
        return {}
    src = context.get("pybaseball_source")
    if src is None:
        return {}
    market_type = meta.get("market_type")
    if market_type in PITCHER_PROP_TYPES:
        return _pitcher_pitch_mix(meta, src)
    if market_type in ("player_home_run", "player_hits"):
        return _batter_pitch_mix(meta, src)
    return {}


# ------------------------------------------------------------------ pitcher
def _pitcher_pitch_mix(meta: dict, src) -> dict:
    name = meta.get("subject_player_name") or meta.get("subject_player")
    arsenal = _arsenal(src, name)
    if not arsenal:
        return {}
    whiff = _usage_weighted_whiff(arsenal)
    if whiff is None:
        return {}
    factor = _clamp(whiff / _LEAGUE_ARSENAL_WHIFF, _K_LO, _K_HI)
    return {
        "pitch_mix_arsenal_whiff": round(whiff, 4),
        "pitch_mix_pitch_count": len(arsenal),
        "pitch_mix_k_factor": round(factor, 3),
    }


# ------------------------------------------------------------------- batter
def _batter_pitch_mix(meta: dict, src) -> dict:
    """A hitter's HR/hits nudge from their whiff exposure to the OPPOSING
    starter's arsenal. Requires both the opposing arsenal and the batter's
    per-pitch whiff; abstains (``{}``) when either is missing."""
    opp = meta.get("probable_pitcher_opponent")
    batter = meta.get("subject_player_name") or meta.get("subject_player")
    if not opp or not batter:
        return {}
    arsenal = _arsenal(src, opp)
    batter_rates = _batter_rates(src, batter)
    if not arsenal or not batter_rates:
        return {}
    exposure = _arsenal_whiff_exposure(arsenal, batter_rates)
    if exposure is None:
        return {}
    # Higher whiff exposure to this arsenal → fewer balls in play → lower HR/hits.
    factor = _clamp(_LEAGUE_ARSENAL_WHIFF / exposure, _HR_LO, _HR_HI)
    key = "pitch_mix_hr_factor" if meta.get("market_type") == "player_home_run" \
        else "pitch_mix_hits_factor"
    return {"pitch_mix_batter_whiff_exposure": round(exposure, 4),
            key: round(factor, 3)}


# ------------------------------------------------------------------- helpers
def _arsenal(src, name: str) -> dict:
    if not name or not hasattr(src, "get_pitcher_arsenal"):
        return {}
    try:
        return src.get_pitcher_arsenal(name) or {}
    except Exception as exc:  # noqa: BLE001
        log.info("mlb pitch_mix: arsenal fetch failed: %s", exc)
        return {}


def _batter_rates(src, name: str) -> dict:
    if not name or not hasattr(src, "get_batter_pitch_type_rates"):
        return {}
    try:
        return src.get_batter_pitch_type_rates(name) or {}
    except Exception as exc:  # noqa: BLE001
        log.info("mlb pitch_mix: batter rates fetch failed: %s", exc)
        return {}


def _usage_weighted_whiff(arsenal: dict):
    """Sum(usage * whiff) / Sum(usage) across the arsenal, or None when no pitch
    carries both a usage and a whiff."""
    num = den = 0.0
    for pt in arsenal.values():
        usage = pt.get("usage")
        whiff = pt.get("whiff_pct")
        if usage is None or whiff is None:
            continue
        num += float(usage) * float(whiff)
        den += float(usage)
    if den <= 0:
        return None
    return num / den


def _arsenal_whiff_exposure(arsenal: dict, batter_rates: dict):
    """Usage-weighted blend of the batter's own whiff on each pitch type in the
    arsenal, or None when no pitch type overlaps with batter data."""
    num = den = 0.0
    for pitch_type, pt in arsenal.items():
        usage = pt.get("usage")
        b = batter_rates.get(pitch_type) or {}
        b_whiff = b.get("whiff_pct")
        if usage is None or b_whiff is None:
            continue
        num += float(usage) * float(b_whiff)
        den += float(usage)
    if den <= 0:
        return None
    return num / den


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(value)))
