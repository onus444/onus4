"""Per-prop-type calibration tracks and live-tuned blend weights.

Single responsibility: read SETTLED prop decisions, split them by prop type
(strikeouts / home-run / hits), and from each type's Brier track recommend how
much the model should lean on recent rolling form vs the season rate. A type
whose season-anchored price is poorly calibrated (high Brier) earns more rolling
weight; a type with too few settlements falls back to the configured prior
(documented no-op). Pure reads + arithmetic — no pricing, no mutation of config.

The niche calls ``blend_weight_overrides`` once per scan and hands the result to
the models through the predict context; ``blend_weight_for`` is what a model
calls to get its effective weight (an operator config pin wins over the learned
value, which wins over the global default).
"""

from __future__ import annotations

import logging

from config import cfg_get
from niches.mlb.labels import PLAYER_PROP_TYPES

log = logging.getLogger(__name__)

# Brier at/below this is considered well-calibrated (no extra rolling lean);
# above it, each point of excess shifts weight toward recent form.
_GOOD_BRIER = 0.18
_WEIGHT_LO, _WEIGHT_HI = 0.20, 0.60

# market_type -> config-key suffix for an operator weight pin.
_SUFFIX = {
    "player_strikeouts": "strikeouts",
    "player_home_run": "hr",
    "player_hits": "hits",
}


def prop_calibration_by_type(memory, niche: str = "mlb",
                             limit: int = 1000) -> dict:
    """``{market_type: {n, brier, hit_rate}}`` over settled prop decisions.

    Empty when there are no settled prop decisions yet. Best-effort — a store
    error yields ``{}`` rather than raising."""
    try:
        decisions = memory.get_resolved_decisions(niche=niche, limit=limit)
    except Exception:  # noqa: BLE001
        return {}
    agg: dict[str, dict] = {}
    for d in decisions or []:
        mt = d.get("market_type")
        if mt not in PLAYER_PROP_TYPES:
            continue
        brier = d.get("brier_contribution")
        if brier is None:
            continue
        rec = agg.setdefault(mt, {"n": 0, "brier_sum": 0.0, "correct": 0})
        rec["n"] += 1
        rec["brier_sum"] += float(brier)
        if d.get("correct"):
            rec["correct"] += 1
    out: dict[str, dict] = {}
    for mt, rec in agg.items():
        n = rec["n"]
        out[mt] = {"n": n, "brier": round(rec["brier_sum"] / n, 4),
                   "hit_rate": round(rec["correct"] / n, 3)}
    return out


def recommended_blend_weight(stats: dict | None, default: float,
                             min_sample: int) -> float:
    """The rolling-form blend weight a prop type has earned from its settlements.

    Below ``min_sample`` settled decisions → the prior ``default`` (no-op). With
    enough sample, lean harder on recent form the more the Brier exceeds the
    well-calibrated band, clamped to a sane range so a noisy track never swings
    the price wildly."""
    if not stats or stats.get("n", 0) < min_sample:
        return default
    brier = stats.get("brier")
    if brier is None:
        return default
    excess = max(0.0, float(brier) - _GOOD_BRIER)
    weight = default + min(0.25, excess)
    return round(max(_WEIGHT_LO, min(_WEIGHT_HI, weight)), 3)


def blend_weight_overrides(memory, config, niche: str = "mlb") -> dict:
    """``{market_type: weight}`` overrides for this scan. An operator config pin
    (``mlb_blend_weight_strikeouts`` etc.) always wins; otherwise a learned
    weight is included only when it differs from the default. Empty when nothing
    overrides the default."""
    if memory is None:
        return _pins_only(config)
    default = cfg_get(config, "mlb_rolling_blend_weight", 0.35)
    min_sample = cfg_get(config, "mlb_calibration_min_sample", 20)
    cal = prop_calibration_by_type(memory, niche)
    overrides: dict[str, float] = {}
    for mt in PLAYER_PROP_TYPES:
        pin = _pin(config, mt)
        if pin is not None:
            overrides[mt] = pin
            continue
        weight = recommended_blend_weight(cal.get(mt), default, min_sample)
        if weight != default:
            overrides[mt] = weight
    return overrides


def blend_weight_for(context: dict, market_type: str) -> float:
    """A model's effective rolling-blend weight: the per-type override the niche
    computed this scan, else the global default."""
    default = cfg_get(context.get("config"), "mlb_rolling_blend_weight", 0.35)
    overrides = context.get("mlb_blend_weights") or {}
    return overrides.get(market_type, default)


def _pins_only(config) -> dict:
    out: dict[str, float] = {}
    for mt in PLAYER_PROP_TYPES:
        pin = _pin(config, mt)
        if pin is not None:
            out[mt] = pin
    return out


def _pin(config, market_type: str):
    suffix = _SUFFIX.get(market_type)
    if not suffix:
        return None
    val = cfg_get(config, f"mlb_blend_weight_{suffix}", None)
    if val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None
