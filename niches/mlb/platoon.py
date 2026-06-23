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


# Shrinkage for the player-specific split: with K=80 PA, a hitter needs a real
# vs-hand sample before their own platoon split overrides the structural L/R
# table — early season leans on the table, late season on the player.
_SPLIT_K = 80.0


def platoon_patch(meta: dict, context: dict) -> dict:
    """``{platoon_factor, batter_bats, pitcher_throws, ...}`` or ``{}``. Prefers
    the hitter's OWN vs-hand performance (their season split relative to their
    overall line), shrunk by sample toward the generic L/R table — so the platoon
    multiplier is player-specific when the data supports it, structural when it
    doesn't."""
    if meta.get("market_type") == "player_strikeouts":
        return {}  # platoon is a batter-side contact signal
    batter_hand = _batter_hand(meta, context)
    pitcher_hand = _pitcher_hand(meta, context)
    if not batter_hand or not pitcher_hand:
        return {}
    structural = platoon_factor(batter_hand, pitcher_hand)
    patch = {
        "batter_bats": batter_hand,
        "pitcher_throws": pitcher_hand,
    }
    player_factor, pa, extra = _player_platoon(meta, context, pitcher_hand,
                                               structural)
    if player_factor is not None:
        # Shrink the player split toward the structural table by sample size.
        w = pa / (pa + _SPLIT_K)
        factor = max(0.85, min(1.15, (1.0 - w) * structural + w * player_factor))
        patch.update(extra)
        patch["platoon_vs_hand_pa"] = pa
    else:
        factor = structural
    patch["platoon_factor"] = round(factor, 3)
    return patch


def _player_platoon(meta: dict, context: dict, pitcher_hand: str,
                    structural: float):
    """The hitter's own platoon multiplier from their vs-hand OPS relative to
    their overall OPS, plus the sample PA and evidence fields. ``(None, 0, {})``
    when the splits aren't available — the caller falls back to the table."""
    api = context.get("mlb_stats_api")
    pid = meta.get("subject_player_id") or meta.get("player_id")
    if (api is None or not pid
            or not hasattr(api, "get_batter_split_vs_hand")):
        return None, 0, {}
    try:
        split = api.get_batter_split_vs_hand(int(pid), pitcher_hand) or {}
        overall = api.get_batter_season_stats(int(pid)) or {}
    except Exception:  # noqa: BLE001 — optional refinement
        return None, 0, {}
    vs_ops = split.get("ops")
    pa = split.get("pa") or 0
    overall_ops = _ops(overall)
    if not vs_ops or not overall_ops or pa <= 0:
        return None, 0, {}
    ratio = max(0.80, min(1.25, float(vs_ops) / overall_ops))
    return ratio, int(pa), {
        "batter_vs_hand_ops": round(float(vs_ops), 3),
        "batter_overall_ops": round(overall_ops, 3),
    }


def _ops(season: dict) -> float | None:
    obp, slg = season.get("OBP"), season.get("SLG")
    if obp is None or slg is None:
        return None
    return float(obp) + float(slg)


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
