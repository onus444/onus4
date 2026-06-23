"""xStats regression signal — where a hitter's surface stats lag (or lead) his
expected stats, i.e. where the market is most likely mispricing him.

Single responsibility: turn a Statcast batter profile (expected vs observed rates,
from Baseball Savant) into a mean-reversion signal for the prop at hand — a signed
delta, a strength tier, a direction (due up = unlucky/buy, due down = hot/fade),
and a plain-language note. This is the heart of finding VALUE: the model already
prices the expected rate, but the market often prices the cold/hot surface line,
and the gap between them is the edge.

Holds no fetching beyond reading the source it's handed, and no pricing (the
model's job). Pure functions over a profile dict; never raises.
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)

# Which (expected, observed, label) triple settles each batter prop's regression.
_PAIR = {
    "player_hits": ("xba", "obs_ba", "expected average"),
    "player_total_bases": ("xslg", "obs_slg", "expected slugging"),
    "player_home_run": ("xslg", "obs_slg", "expected slugging"),
}
# A gap (expected − observed) past this is a meaningful mispricing; past the
# STRONG bar it's a headline one. Below _MIN_PA the sample is too thin to trust.
_MIN_DELTA = 0.030
_STRONG_DELTA = 0.060
_MIN_PA = 80


def regression_signal(profile: dict, market_type: str) -> dict:
    """``{regression_delta, regression_strength, regression_due, regression_note}``
    for a batter prop, or ``{}`` when the profile lacks the pair or the sample is
    too thin. ``regression_due`` is 'up' (unlucky → buy) or 'down' (hot → fade)."""
    pair = _PAIR.get(market_type)
    if not profile or not pair:
        return {}
    exp_key, obs_key, label = pair
    exp, obs, pa = profile.get(exp_key), profile.get(obs_key), profile.get("pa")
    if exp is None or obs is None or (pa or 0) < _MIN_PA:
        return {}
    delta = round(float(exp) - float(obs), 4)
    if abs(delta) < _MIN_DELTA:
        return {}
    strong = abs(delta) >= _STRONG_DELTA
    due = "up" if delta > 0 else "down"
    return {
        "regression_delta": delta,
        "regression_strength": "strong" if strong else "mild",
        "regression_due": due,
        "regression_note": _note(profile.get("player") or "the hitter",
                                 label, float(exp), float(obs), delta, due),
    }


def agrees_with_side(due: str | None, side: str) -> bool | None:
    """Whether a regression direction supports a lean: a BACK (YES) is supported
    when the hitter is due UP, a FADE (NO) when he's due DOWN. None when there's
    no signal — so the caller can leave conviction untouched."""
    if not due:
        return None
    yes = str(side).upper() == "YES"
    return (due == "up") if yes else (due == "down")


def _note(player, label, exp, obs, delta, due) -> str:
    if due == "up":
        return (f"{player}'s {label} ({exp:.3f}) is well above his actual "
                f"({obs:.3f}) — unlucky by {abs(delta):.3f}, due to climb")
    return (f"{player}'s {label} ({exp:.3f}) trails his actual ({obs:.3f}) — "
            f"running hot by {abs(delta):.3f}, due to cool")


def regression_patch(meta: dict, context: dict) -> dict:
    """Enrichment patch: the regression signal for this batter prop, read from the
    Statcast profile (cached, so this shares the one leaderboard fetch). ``{}`` for
    pitcher props or when Statcast is unavailable. Never raises."""
    market_type = meta.get("market_type")
    if market_type not in _PAIR:
        return {}
    src = context.get("pybaseball_source")
    if src is None or not hasattr(src, "get_batter_statcast_profile"):
        return {}
    name = meta.get("subject_player_name") or meta.get("subject_player")
    if not name:
        return {}
    try:
        profile = src.get_batter_statcast_profile(name) or {}
    except Exception:  # noqa: BLE001 — regression is best-effort
        log.info("mlb regression: profile fetch failed for %s", name)
        return {}
    return regression_signal(profile, market_type)
