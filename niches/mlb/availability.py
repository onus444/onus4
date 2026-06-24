"""Player availability from the injury report — stop betting players who won't play.

Single responsibility: build one normalized name→injury-status index for the day
(from ESPN's own scoreboard + injury feed, so no MLB→ESPN id mapping is needed),
and turn a subject's presence on it into an enrichment patch: a player ruled OUT
is marked scratched (the existing veto then makes no angle for him), while a
day-to-day tag rides along as a warning. Pure name matching over a prebuilt index;
fetching is the source's job and is done once per scan. Never raises — an absent
or broken feed simply yields no injuries (no false scratches).
"""

from __future__ import annotations

import logging

from niches.mlb.player_names import normalize_player_name

log = logging.getLogger(__name__)

# Status substrings that mean the player will NOT play (a hard scratch). Day-to-
# day / questionable / probable deliberately do NOT scratch — they only warn.
_OUT_MARKERS = ("out", "injured list", "il-", "10-day", "15-day", "60-day",
                "suspended")


def build_injury_index(context: dict) -> dict:
    """``{normalized_name: {status, detail}}`` for every team on today's ESPN
    scoreboard. Built once per scan; ``{}`` when ESPN is unavailable."""
    espn = (context or {}).get("espn_api")
    if espn is None or not hasattr(espn, "get_scoreboard"):
        return {}
    try:
        games = espn.get_scoreboard() or []
    except Exception:  # noqa: BLE001 — availability is best-effort
        return {}
    team_ids = set()
    for g in games:
        for key in ("home_id", "away_id", "home_team_id", "away_team_id"):
            tid = g.get(key)
            if tid:
                team_ids.add(tid)
    index: dict = {}
    for tid in team_ids:
        try:
            injuries = espn.get_team_injuries(tid) or []
        except Exception:  # noqa: BLE001
            continue
        for inj in injuries:
            name = inj.get("player") or inj.get("name") or inj.get("athlete")
            if not name:
                continue
            index[normalize_player_name(name)] = {
                "status": inj.get("status") or "injured",
                "detail": inj.get("description") or inj.get("detail"),
            }
    if index:
        log.info("mlb availability: %d players on the injury report", len(index))
    return index


def _is_out(status: str) -> bool:
    s = (status or "").lower()
    return any(m in s for m in _OUT_MARKERS)


def injury_patch(meta: dict, context: dict) -> dict:
    """Patch the subject's availability from the prebuilt index: scratch a player
    ruled OUT (the veto then drops the angle), or warn for day-to-day. ``{}`` when
    he isn't on the report."""
    index = (context or {}).get("mlb_injury_index") or {}
    if not index:
        return {}
    name = meta.get("subject_player_name") or meta.get("subject_player")
    if not name:
        return {}
    rec = index.get(normalize_player_name(name))
    if not rec:
        return {}
    status = rec.get("status")
    if _is_out(status):
        return {"player_scratched": True,
                "scratch_reason": f"injury: {status}",
                "injury_status": status}
    return {"injury_status": status, "injury_note": f"listed {status}"}
