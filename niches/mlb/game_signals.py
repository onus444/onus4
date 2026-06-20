"""Game-time signal fingerprint — what changed since the last predict?

Single responsibility: assemble a compact fingerprint of lineup, scratch state,
weather near first pitch, and umpire assignment so the re-price layer can detect
material changes without re-fetching everything twice.
"""

from __future__ import annotations

import logging

from config import cfg_get
from niches.mlb.lineup import fetch_lineup, _lineup_fingerprint
from niches.mlb.live_state import fetch_live_state, live_state_fingerprint
from niches.mlb.umpire_factors import fetch_home_plate_umpire

log = logging.getLogger(__name__)


def compute_fingerprint(game: dict, meta: dict, context: dict) -> dict:
    """Everything that should trigger a fresh prop price when it moves."""
    pk = (game or meta or {}).get("matched_game_pk") or (game or {}).get("game_id")
    fp: dict = {"game_pk": pk}
    lineup = fetch_lineup(pk, context)
    if lineup:
        fp["lineup"] = _lineup_fingerprint(lineup)
        fp["lineup_confirmed"] = bool(lineup.get("confirmed"))
    fp["probable_pitchers"] = [
        game.get("probable_pitcher_home_id"),
        game.get("probable_pitcher_away_id"),
    ]
    ump = fetch_home_plate_umpire(pk, context)
    if ump:
        fp["umpire"] = ump
    wx = _weather_sig(meta, context)
    if wx:
        fp["weather"] = wx
    # In-game state (inning / pitch count bucket / pitching change / score). Only
    # populated for a LIVE game and only when live re-pricing is enabled — a
    # pregame prop fingerprints exactly as before. This is what makes a live
    # K-over re-price when the starter is pulled or nears a pitch limit.
    if cfg_get(context.get("config"), "mlb_live_reprice_enabled", True):
        live = live_state_fingerprint(fetch_live_state(pk, context), meta)
        if live is not None:
            fp["live_state"] = live
    return fp


def fingerprint_changed(old: dict | None, new: dict) -> bool:
    """True when a material field moved. First observation is baseline-only."""
    if not old or not isinstance(old, dict):
        return False
    keys = ("lineup", "lineup_confirmed", "umpire", "weather",
            "probable_pitchers", "live_state")
    for k in keys:
        if old.get(k) != new.get(k):
            return True
    return False


def _weather_sig(meta: dict, context: dict) -> str | None:
    """Rounded weather signature at game time for change detection."""
    meteo = context.get("open_meteo")
    if meteo is None or not hasattr(meteo, "get_game_time_weather"):
        return None
    from niches.mlb.known_teams import team_context
    home_id = meta.get("home_team_id")
    ctx = team_context(int(home_id)) if home_id else None
    if not ctx or ctx.get("is_dome"):
        return "dome"
    lat, lng = ctx.get("stadium_lat"), ctx.get("stadium_lng")
    gdt = meta.get("game_datetime") or meta.get("resolved_game_datetime")
    if lat is None or lng is None or not gdt:
        return None
    try:
        wx = meteo.get_game_time_weather(lat, lng, gdt)
    except Exception:  # noqa: BLE001
        return None
    if not wx:
        return None
    temp = wx.get("temperature_f")
    wind = wx.get("wind_speed_mph")
    precip = wx.get("precipitation_probability") or wx.get("precipitation_mm")
    return f"t{round(float(temp or 0))}w{round(float(wind or 0))}p{round(float(precip or 0), 2)}"
