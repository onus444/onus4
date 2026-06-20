"""Home-plate umpire strike-zone tendencies.

Single responsibility: resolve tonight's home-plate umpire and map them to a
precomputed K-rate multiplier (pitcher strikeout props) and a slight hits
contact factor. Curated table — extensible as the system learns more umpires.
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)

# K multiplier vs league average (>1 = more K-friendly zone). Sources: public
# umpire scorecards / historical K% vs expected; rounded for stability.
_UMPIRE_K_FACTOR = {
    "vic carapazza": 1.06,
    "cb bucknor": 0.94,
    "angel hernandez": 0.93,
    "marvin hudson": 0.95,
    "dan bellino": 1.05,
    "ryan additon": 1.04,
    "shane livensparger": 1.03,
    "jordan baker": 1.02,
    "clint vondrak": 1.01,
    "nic lentz": 0.96,
    "manny gonzalez": 0.97,
    "will little": 1.00,
    "jerry meals": 0.98,
    "bill miller": 0.99,
    "tripp gibson": 1.01,
    "lance barrett": 1.02,
    "mark ripperger": 1.03,
    "adam hamari": 1.01,
    "chad fairchild": 0.99,
}


def umpire_patch(game: dict, context: dict) -> dict:
    """``{home_plate_umpire, umpire_k_factor, umpire_hits_factor}`` or ``{}``."""
    pk = (game or {}).get("game_id") or (game or {}).get("matched_game_pk")
    name = fetch_home_plate_umpire(pk, context)
    if not name:
        return {}
    k_factor = umpire_k_factor(name)
    # Slightly inverse for hits — wide zones suppress contact quality less than Ks.
    hits_factor = max(0.95, min(1.05, 2.0 - k_factor))
    return {
        "home_plate_umpire": name,
        "umpire_k_factor": round(k_factor, 3),
        "umpire_hits_factor": round(hits_factor, 3),
    }


def fetch_home_plate_umpire(game_pk, context) -> str | None:
    api = context.get("mlb_stats_api")
    if api is None or game_pk is None or not hasattr(api, "get_game_officials"):
        return None
    try:
        officials = api.get_game_officials(int(game_pk))
    except Exception as exc:  # noqa: BLE001
        log.info("mlb umpire: officials fetch failed: %s", exc)
        return None
    for o in officials or []:
        otype = str(o.get("official_type") or "").lower()
        if "home" in otype:
            return o.get("full_name")
    return None


def umpire_k_factor(umpire_name: str) -> float:
    key = (umpire_name or "").strip().lower()
    return _UMPIRE_K_FACTOR.get(key, 1.0)
