"""Walk-prop pair enrichment — PA-level batter-vs-pitcher walk history.

Single responsibility: for a batter-walks prop, read the pair's CAREER
plate-appearance record against today's opposing starter (the Stats API
vsPlayer split — how often THIS pitcher walks THIS batter) and stamp it as
metadata: the raw pair counts, and the "pitches around him" flag when the pair
walk rate materially exceeds the batter's own baseline on an adequate sample —
the differentiated insight that separates broad plate discipline from a pitcher
actively avoiding a hitter.

This complements (does not replace) the shared outcome-level matchup blend in
``matchup_history`` — that one accumulates settled PROP outcomes with the
shared shrinkage formula; this one reads dense PA-level history and is
stronger-when-dense. The walks MODEL owns all rate math; this module only
gathers and flags. Every step degrades to an absent key, never a crash.
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)

# The pair sample below which no claim is made. 10 career PA is the floor for
# the flag; the model's own blend weight handles smaller samples smoothly.
_MIN_PA_FOR_FLAG = 10
_MIN_BB_FOR_FLAG = 3
# "Materially exceeds": at least 1.5x the batter's baseline AND +5pp absolute,
# so a tiny baseline can't trip the flag on noise.
_FLAG_RATIO = 1.5
_FLAG_MARGIN = 0.05


def walk_pair_patch(meta: dict, context: dict) -> dict:
    """Metadata patch for a batter-walks prop: ``walk_pair_pa``,
    ``walk_pair_bb``, ``walk_pair_bb_rate``, and (when the history says so)
    ``pitches_around_flag`` + ``pitches_around_note``. Empty for other prop
    types, unresolved pairs, or never-met pairs."""
    if meta.get("market_type") != "player_walks":
        return {}
    api = context.get("mlb_stats_api")
    batter_id = meta.get("subject_player_id")
    pitcher_id = meta.get("probable_pitcher_opponent_id")
    if api is None or not batter_id or not pitcher_id \
            or not hasattr(api, "get_batter_vs_pitcher"):
        return {}
    try:
        vs = api.get_batter_vs_pitcher(int(batter_id), int(pitcher_id)) or {}
    except Exception as exc:  # noqa: BLE001 — enrichment is best-effort
        log.info("mlb walk_matchup: vsPlayer failed for %s vs %s: %s",
                 batter_id, pitcher_id, exc)
        return {}
    pa, bb = vs.get("PA") or 0, vs.get("BB") or 0
    if pa <= 0:
        return {}
    rate = bb / pa
    patch = {
        "walk_pair_pa": int(pa),
        "walk_pair_bb": int(bb),
        "walk_pair_bb_rate": round(rate, 4),
    }
    baseline = _batter_bb_rate(api, batter_id)
    if (baseline is not None and pa >= _MIN_PA_FOR_FLAG
            and bb >= _MIN_BB_FOR_FLAG
            and rate >= _FLAG_RATIO * baseline
            and rate - baseline >= _FLAG_MARGIN):
        pitcher = (meta.get("probable_pitcher_opponent")
                   or meta.get("opposing_pitcher_name") or "The starter")
        patch["pitches_around_flag"] = True
        patch["pitches_around_note"] = (
            f"{pitcher} has walked him {bb} times in {pa} career PA "
            f"({rate:.0%} vs his {baseline:.0%} overall) — pitches around him")
    return patch


def _batter_bb_rate(api, batter_id) -> float | None:
    """The batter's own season BB-per-PA baseline, or None."""
    if not hasattr(api, "get_batter_season_stats"):
        return None
    try:
        season = api.get_batter_season_stats(int(batter_id)) or {}
    except Exception:  # noqa: BLE001
        return None
    bb, pa = season.get("BB"), season.get("PA")
    if not bb or not pa:
        return None
    return float(bb) / float(pa)
