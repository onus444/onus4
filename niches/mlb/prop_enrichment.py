"""Prop enrichment composer — one patch seam for all game-time features.

Single responsibility: after ``resolve_prop_game`` and ``build_matchup_patch``,
call every enrichment module (lineup, platoon, workload, rolling form,
Statcast, umpire) and merge their metadata patches. The niche calls ONLY this
function so models stay dumb and each concern stays in its own file.
"""

from __future__ import annotations

import logging

from niches.mlb.availability import injury_patch, opp_injury_patch
from niches.mlb.labels import PITCHER_PROP_TYPES
from niches.mlb.lineup import lineup_patch
from niches.mlb.live_state import live_state_patch
from niches.mlb.pitch_mix import pitch_mix_patch
from niches.mlb.player_knowledge import MLBPlayerKnowledge
from niches.mlb.player_names import normalize_player_name
from niches.mlb.platoon import platoon_patch
from niches.mlb.regression import regression_patch
from niches.mlb.rolling_form import rolling_form_patch
from niches.mlb.statcast_enrichment import statcast_patch
from niches.mlb.stolen_base_enrichment import stolen_base_patch
from niches.mlb.umpire_factors import umpire_patch
from niches.mlb.walk_matchup import walk_pair_patch
from niches.mlb.workload import workload_patch

log = logging.getLogger(__name__)


def _merge(patch: dict, label: str, fn, *args) -> dict:
    try:
        part = fn(*args)
    except Exception:  # noqa: BLE001
        log.exception("mlb enrichment: %s failed", label)
        part = {}
    if part:
        patch = {**patch, **part}
    return patch


def build_prop_enrichment_patch(game: dict, meta: dict, context: dict) -> dict:
    """Merged metadata patch from all enrichment layers. Never raises."""
    meta = {**meta, **_ensure_subject_id(meta, context)}
    patch: dict = {}
    patch = _merge(patch, "lineup", lineup_patch, game, meta, context)
    # Injury report: a player ruled OUT is scratched here so the veto drops the
    # angle (you never bet someone who isn't playing); day-to-day rides as a warn.
    patch = _merge(patch, "injury", injury_patch, {**meta, **patch}, context)
    # Opponent-side injuries (pitcher props): a weakened opposing lineup,
    # stamped as evidence/training signal — not a probability factor yet.
    if meta.get("market_type") in PITCHER_PROP_TYPES:
        patch = _merge(patch, "opp_injury", opp_injury_patch,
                       {**meta, **patch}, context)
    m = {**meta, **patch}
    patch = _merge(patch, "workload", workload_patch, m, context)
    m = {**meta, **patch}
    patch = _merge(patch, "platoon", platoon_patch, m, context)
    patch = _merge(patch, "statcast", statcast_patch, m, context)
    patch = _merge(patch, "regression", regression_patch, m, context)
    patch = _merge(patch, "pitch_mix", pitch_mix_patch, m, context)
    patch = _merge(patch, "umpire", umpire_patch, game, context)
    patch = _merge(patch, "rolling", rolling_form_patch, m, context)
    # Speed/catcher/attempt layers — a no-op for every non-SB prop type.
    m = {**meta, **patch}
    patch = _merge(patch, "stolen_base", stolen_base_patch, game, m, context)
    # PA-level pair walk history — a no-op for every non-walks prop type.
    m = {**meta, **patch}
    patch = _merge(patch, "walk_pair", walk_pair_patch, m, context)
    patch = _merge(patch, "live_state", live_state_patch, game, m, context)
    return patch


def _ensure_subject_id(meta: dict, context: dict) -> dict:
    """Resolve ``subject_player_id`` early so lineup/rolling layers can run."""
    if meta.get("subject_player_id"):
        return {}
    memory = context.get("memory")
    repo = getattr(memory, "mlb_players", None) if memory else None
    if repo is None:
        return {}
    name = meta.get("subject_player_name") or meta.get("subject_player")
    if not name:
        return {}
    know = MLBPlayerKnowledge(repo, context.get("mlb_stats_api"))
    rid = know.resolve_id(
        name, mlb_id=meta.get("subject_player_id"),
        team_id=meta.get("subject_player_team_id"),
        position="P" if meta.get("market_type") in PITCHER_PROP_TYPES else None)
    return {"subject_player_id": rid} if rid else {}
