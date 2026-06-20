"""Left/right platoon factors for batter vs pitcher matchups.

Single responsibility: given each player's bat/throw side, produce a neutral-
defaulting multiplier that nudges HR/hits rates for classic platoon edges. Uses
stored player profiles from the Stats API; never fabricates handedness.
"""

from __future__ import annotations

import logging
from typing import Optional

log = logging.getLogger(__name__)

# Batter-hand vs pitcher-hand multipliers (HR/hits contact skill).
_PLATOON = {
    ("L", "R"): 1.08,
    ("R", "L"): 1.06,
    ("S", "R"): 1.04,
    ("S", "L"): 1.03,
    ("L", "L"): 0.92,
    ("R", "R"): 1.00,
    ("S", "S"): 1.00,
}


def platoon_patch(meta: dict, context: dict) -> dict:
    """``{platoon_factor, batter_bats, pitcher_throws}`` or ``{}``."""
    if meta.get("market_type") == "player_strikeouts":
        return {}  # platoon is a batter-side contact signal
    batter_hand = _batter_hand(meta, context)
    pitcher_hand = _pitcher_hand(meta, context)
    if not batter_hand or not pitcher_hand:
        return {}
    factor = platoon_factor(batter_hand, pitcher_hand)
    return {
        "batter_bats": batter_hand,
        "pitcher_throws": pitcher_hand,
        "platoon_factor": round(factor, 3),
    }


def platoon_factor(batter_bats: str, pitcher_throws: str) -> float:
    """Neutral 1.0 when unknown pairing; clamped to a sane band."""
    b = _norm_hand(batter_bats)
    p = _norm_hand(pitcher_throws)
    if b == "S":
        # Switch hitters bat opposite the pitcher hand in practice.
        b = "R" if p == "L" else "L" if p == "R" else "S"
    raw = _PLATOON.get((b, p), 1.0)
    return max(0.85, min(1.15, raw))


def _batter_hand(meta: dict, context: dict) -> Optional[str]:
    pid = meta.get("subject_player_id") or meta.get("player_id")
    return _profile_hand(context, pid, "bats")


def _pitcher_hand(meta: dict, context: dict) -> Optional[str]:
    pid = meta.get("probable_pitcher_opponent_id")
    name = meta.get("probable_pitcher_opponent") or meta.get("opposing_pitcher_name")
    api = context.get("mlb_stats_api")
    if pid is None and name and api and hasattr(api, "get_player_id"):
        try:
            pid = api.get_player_id(name)
        except Exception:  # noqa: BLE001
            pid = None
    return _profile_hand(context, pid, "throws")


def _profile_hand(context, player_id, field: str) -> Optional[str]:
    api = context.get("mlb_stats_api")
    if api is None or not player_id or not hasattr(api, "get_player_profile"):
        return None
    try:
        prof = api.get_player_profile(int(player_id))
    except Exception:  # noqa: BLE001
        return None
    if not prof:
        return None
    return prof.get(field)


def _norm_hand(code) -> str:
    s = str(code or "").strip().upper()[:1]
    return s if s in ("L", "R", "S") else ""
