"""Stolen-base matchup enrichment — speed, catcher arm, attempt profile.

Single responsibility: for a stolen-base prop, gather the three layers the
season SB/G rate alone misses — the runner's measured sprint speed (Savant),
the opposing catcher's caught-stealing rate (a fast runner vs a weak arm is a
much stronger signal than raw speed), and the runner's own attempt success
rate — and stamp each as a bounded multiplicative factor plus a human-readable
reason. The model multiplies the factors into its Poisson mean; this module
does NO probability math and no I/O beyond the dumb source accessors.

Every layer degrades to absent (factor omitted, mean unchanged) — matching how
the other prop models treat optional matchup layers, so confidence rises only
when the layers are actually present.
"""

from __future__ import annotations

import logging

from niches.mlb.lineup import fetch_lineup

log = logging.getLogger(__name__)

# League reference points (v1 constants, revisit against settled outcomes):
# Savant league-average sprint speed ≈ 27 ft/s (30+ elite); league
# caught-stealing rate ≈ 20% under the post-2023 rules; league steal success
# ≈ 78% — a runner attempting below ~72% is running himself into outs.
_LEAGUE_SPRINT_SPEED = 27.0
_LEAGUE_CS_PCT = 0.20
_LEAGUE_SB_SUCCESS = 0.75
_MIN_ATTEMPTS_FOR_SUCCESS = 5


def stolen_base_patch(game: dict, meta: dict, context: dict) -> dict:
    """Metadata patch for a stolen-base prop: ``sprint_speed_fps`` +
    ``sb_speed_factor``, ``opp_catcher_*`` + ``sb_catcher_factor``,
    ``sb_success_rate`` + ``sb_success_factor``, and ``sb_reasons`` (the card
    bullets). Empty for every other prop type and on any failure."""
    if meta.get("market_type") != "player_stolen_bases":
        return {}
    patch: dict = {}
    reasons: list[str] = []
    _add_speed(patch, reasons, meta, context)
    _add_catcher(patch, reasons, game, meta, context)
    _add_success_rate(patch, reasons, meta, context)
    if reasons:
        patch["sb_reasons"] = reasons
    return patch


# ------------------------------------------------------------------ layers
def _add_speed(patch: dict, reasons: list, meta: dict, context: dict) -> None:
    source = context.get("pybaseball_source")
    name = meta.get("subject_player_name") or meta.get("subject_player")
    if source is None or not name \
            or not hasattr(source, "get_sprint_speed"):
        return
    try:
        speed = (source.get_sprint_speed(name) or {}).get("sprint_speed_fps")
    except Exception as exc:  # noqa: BLE001 — enrichment is best-effort
        log.info("mlb sb_enrichment: sprint speed failed for %s: %s",
                 name, exc)
        return
    if speed is None:
        return
    # ±1 ft/s vs league average moves the mean ~12%; bounded so an outlier
    # reading can't dominate the season rate.
    factor = _clamp(1.0 + 0.12 * (float(speed) - _LEAGUE_SPRINT_SPEED),
                    0.70, 1.40)
    patch["sprint_speed_fps"] = round(float(speed), 2)
    patch["sb_speed_factor"] = round(factor, 3)
    tier = "elite" if speed >= 29.0 else \
        "above-average" if speed >= 27.5 else \
        "average" if speed >= 26.5 else "below-average"
    reasons.append(f"sprint speed {speed:.1f} ft/s ({tier})")


def _add_catcher(patch: dict, reasons: list, game: dict, meta: dict,
                 context: dict) -> None:
    api = context.get("mlb_stats_api")
    if api is None or not hasattr(api, "get_catcher_caught_stealing"):
        return
    catcher = _opposing_catcher(game, meta, context)
    if not catcher:
        return
    try:
        line = api.get_catcher_caught_stealing(catcher["player_id"]) or {}
    except Exception as exc:  # noqa: BLE001
        log.info("mlb sb_enrichment: catcher stats failed: %s", exc)
        return
    cs_pct = line.get("cs_pct")
    if cs_pct is None:
        return
    # A weak arm (10% CS) lifts the mean ~12%; an elite one (35%+) cuts it.
    factor = _clamp(1.0 + 1.2 * (_LEAGUE_CS_PCT - float(cs_pct)), 0.75, 1.25)
    patch["opp_catcher_name"] = catcher.get("name")
    patch["opp_catcher_id"] = catcher.get("player_id")
    patch["opp_catcher_cs_pct"] = round(float(cs_pct), 3)
    patch["sb_catcher_factor"] = round(factor, 3)
    arm = "weak arm" if cs_pct < 0.15 else \
        "average arm" if cs_pct < 0.27 else "strong arm"
    reasons.append(f"opposing catcher {catcher.get('name')} throws out "
                   f"{cs_pct:.0%} of runners ({arm})")


def _add_success_rate(patch: dict, reasons: list, meta: dict,
                      context: dict) -> None:
    api = context.get("mlb_stats_api")
    pid = meta.get("subject_player_id")
    if api is None or not pid \
            or not hasattr(api, "get_batter_season_stats"):
        return
    try:
        season = api.get_batter_season_stats(pid) or {}
    except Exception as exc:  # noqa: BLE001
        log.info("mlb sb_enrichment: season line failed for %s: %s", pid, exc)
        return
    sb, cs = season.get("SB") or 0, season.get("CS") or 0
    attempts = sb + cs
    if attempts < _MIN_ATTEMPTS_FOR_SUCCESS:
        return
    success = sb / attempts
    # Success rate tempers the attempt volume mildly: a 90% burner keeps his
    # green light; a sub-65% runner gets it taken away.
    factor = _clamp(1.0 + 0.6 * (success - _LEAGUE_SB_SUCCESS), 0.85, 1.15)
    patch["sb_success_rate"] = round(success, 3)
    patch["sb_attempts"] = attempts
    patch["sb_success_factor"] = round(factor, 3)
    reasons.append(f"{sb}-for-{attempts} stealing ({success:.0%} success)")


def _opposing_catcher(game: dict, meta: dict, context: dict) -> dict | None:
    """The opposing lineup's listed catcher ``{player_id, name}`` (position C
    in the posted batting order), or None until lineups post. The subject's
    side is resolved by team id against the game's home/away ids."""
    pk = meta.get("matched_game_pk") or (game or {}).get("game_id")
    subject_team = meta.get("subject_player_team_id")
    home_id = (game or {}).get("home_id") or meta.get("home_team_id")
    if pk is None or subject_team is None or home_id is None:
        return None
    try:
        lineup = fetch_lineup(pk, context) or {}
    except Exception:  # noqa: BLE001
        return None
    opp_side = "away" if int(subject_team) == int(home_id) else "home"
    for entry in ((lineup.get(opp_side) or {}).get("batting_order") or []):
        if entry.get("position") == "C":
            return {"player_id": entry.get("player_id"),
                    "name": entry.get("name")}
    return None


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))
