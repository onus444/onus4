"""Confirmed lineup → expected plate appearances and scratch detection.

Single responsibility: fetch the posted batting order for a game, translate
batting-order slot into expected PA, and detect when the prop subject is NOT in
the lineup (scratch/bench). The quant models abstain on scratches instead of
pricing a phantom 4.1-PA estimate.
"""

from __future__ import annotations

import logging
from typing import Optional

from niches.mlb.labels import PITCHER_PROP_TYPES
from niches.mlb.player_names import normalize_player_name

log = logging.getLogger(__name__)

# Typical PA by batting-order slot (1–9) from league averages.
_ORDER_PA = {
    1: 4.8, 2: 4.6, 3: 4.5, 4: 4.4, 5: 4.3,
    6: 4.2, 7: 4.1, 8: 4.0, 9: 3.9,
}
_DEFAULT_PA = 4.1


def fetch_lineup(game_pk, context) -> Optional[dict]:
    """The parsed lineup dict from ``mlb_stats_api.get_game_lineup``, or None."""
    api = context.get("mlb_stats_api")
    if api is None or game_pk is None or not hasattr(api, "get_game_lineup"):
        return None
    try:
        return api.get_game_lineup(int(game_pk))
    except Exception as exc:  # noqa: BLE001
        log.info("mlb lineup: fetch failed for pk=%s: %s", game_pk, exc)
        return None


def lineup_patch(game: dict, meta: dict, context: dict) -> dict:
    """Metadata patch from confirmed lineups: ``expected_pa``, lineup flags,
    scratch veto fields. Empty when lineups aren't posted yet."""
    pk = (game or meta or {}).get("matched_game_pk") or (game or {}).get("game_id")
    lineup = fetch_lineup(pk, context)
    if not lineup:
        return {}
    patch: dict = {
        "lineup_confirmed": bool(lineup.get("confirmed")),
        "lineup_fingerprint": _lineup_fingerprint(lineup),
    }
    market_type = meta.get("market_type")
    if market_type in PITCHER_PROP_TYPES:
        patch.update(_pitcher_lineup_patch(lineup, meta))
    else:
        patch.update(_batter_lineup_patch(lineup, meta))
    return patch


def is_scratched(meta: dict) -> bool:
    """True when a confirmed lineup exists and the subject is absent."""
    return bool(meta.get("player_scratched"))


def expected_pa_from_lineup(lineup: dict, player_id, player_name,
                            is_home: bool) -> Optional[float]:
    """PA estimate from batting-order slot when the player is in the order."""
    side = (lineup.get("home") if is_home else lineup.get("away")) or {}
    order = side.get("batting_order") or []
    want_id = int(player_id) if player_id else None
    want_name = normalize_player_name(player_name or "")
    for entry in order:
        eid = entry.get("player_id")
        if want_id and eid == want_id:
            return _ORDER_PA.get(int(entry.get("order") or 0), _DEFAULT_PA)
        if want_name and normalize_player_name(entry.get("name") or "") == want_name:
            return _ORDER_PA.get(int(entry.get("order") or 0), _DEFAULT_PA)
    return None


# ------------------------------------------------------------------ internals
def _pitcher_lineup_patch(lineup: dict, meta: dict) -> dict:
    """Pitcher props: confirm the subject is the listed starter when known."""
    is_home = meta.get("is_home")
    if is_home is None:
        return {}
    side = lineup.get("home") if is_home else lineup.get("away")
    if not side:
        return {}
    listed_id = side.get("pitcher_id")
    subject_id = meta.get("subject_player_id")
    patch: dict = {}
    if listed_id and subject_id and int(listed_id) != int(subject_id):
        patch["player_scratched"] = True
        patch["scratch_reason"] = "not_listed_starter"
    return patch


def _batter_lineup_patch(lineup: dict, meta: dict) -> dict:
    is_home = meta.get("is_home")
    if is_home is None:
        return {}
    pa = expected_pa_from_lineup(
        lineup, meta.get("subject_player_id"),
        meta.get("subject_player_name") or meta.get("subject_player"),
        bool(is_home))
    patch: dict = {}
    if lineup.get("confirmed"):
        if pa is None:
            patch["player_scratched"] = True
            patch["scratch_reason"] = "not_in_confirmed_lineup"
        else:
            patch["expected_pa"] = round(pa, 2)
            patch["lineup_slot_pa"] = round(pa, 2)
    elif pa is not None:
        patch["expected_pa"] = round(pa, 2)
    return patch


def _lineup_fingerprint(lineup: dict) -> str:
    """Stable hash input for game-signal change detection."""
    parts: list[str] = []
    for side_key in ("home", "away"):
        side = lineup.get(side_key) or {}
        ids = [str(e.get("player_id")) for e in (side.get("batting_order") or [])
               if e.get("player_id")]
        parts.append(f"{side_key}:{'-'.join(ids)}")
        if side.get("pitcher_id"):
            parts.append(f"{side_key}p:{side['pitcher_id']}")
    return "|".join(parts)
