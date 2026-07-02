"""Player-prop matchup assembly.

Single responsibility: given a player-prop market's metadata (already enriched by
game resolution) and the predict context, produce a flat metadata PATCH of the
opposing-side facts a prop model needs — the opposing starter's HR/9 and K/9, the
ballpark factor, and the opposing lineup's team strikeout rate. It owns no
prediction math (that is each model's job) and no ticker parsing (the parser's
job); it only reads data sources and hands models honest, neutral-defaulting
facts. Every fact is optional: when the game or a player can't be resolved the
key is simply absent and the model falls back to the player's own rate.

This is the seam that makes "matchup edges" (a hitter vs THIS pitcher, a pitcher
vs THIS lineup) reusable across every current and future prop type.
"""

from __future__ import annotations

import logging
from typing import Optional

from niches.mlb.labels import PITCHER_PROP_TYPES
from niches.mlb.matchup_history import read_pair
from niches.mlb.park_factors import park_hr_factor
from niches.mlb.player_knowledge import MLBPlayerKnowledge

log = logging.getLogger(__name__)


def build_matchup_patch(meta: dict, context: dict) -> dict:
    """Opposing-side facts for the prop in ``meta``, as a metadata patch. Returns
    ``{}`` when nothing resolves — never raises, never fabricates."""
    try:
        market_type = meta.get("market_type")
        if market_type in PITCHER_PROP_TYPES:
            patch = _pitcher_subject_patch(meta, context)
        else:
            patch = _batter_subject_patch(meta, context)
        # Durable head-to-head record for THIS pair (read against the opponent the
        # patch just resolved). Lets the model shrink toward the empirical pair
        # rate and the AI cite the history — it sharpens as more days settle.
        hist = read_pair(
            context.get("memory"), market_type,
            meta.get("subject_player_name") or meta.get("subject_player"),
            {**meta, **patch})
        if hist:
            patch["matchup_history"] = hist
        return patch
    except Exception:  # noqa: BLE001 — matchup enrichment is best-effort
        log.exception("mlb matchup: build failed for %s",
                      meta.get("market_type"))
        return {}


# --------------------------------------------------------------------- pitcher
def _pitcher_subject_patch(meta: dict, context: dict) -> dict:
    """For a pitcher-strikeout prop: the opposing lineup's team strikeout rate
    (the single most predictive opponent input) and the pitcher's expected IP."""
    patch: dict = {}
    opp_team_id = (meta.get("opponent_team_id")
                   or meta.get("opp_team_id"))
    k_pct = team_strikeout_rate(context, opp_team_id)
    if k_pct is not None:
        patch["opp_team_k_pct"] = round(k_pct, 4)
    return patch


# ---------------------------------------------------------------------- batter
def _batter_subject_patch(meta: dict, context: dict) -> dict:
    """For a batter prop (home run / hits): the opposing starter's HR/9 and K/9
    and the ballpark factor, so the model can lift or shrink the batter's own
    rate for the specific arm and venue they face."""
    patch: dict = {}
    opp_pitcher_name = meta.get("probable_pitcher_opponent")
    opp_pitcher_id = meta.get("probable_pitcher_opponent_id")
    if opp_pitcher_name or opp_pitcher_id:
        hr9, k9, bb9 = _pitcher_rates(context, opp_pitcher_name,
                                      opp_pitcher_id,
                                      meta.get("opponent_team_id"))
        if hr9 is not None:
            patch["opp_pitcher_hr9"] = hr9
        if k9 is not None:
            patch["opp_pitcher_k9"] = k9
        if bb9 is not None:
            patch["opp_pitcher_bb9"] = bb9
        if opp_pitcher_name:
            patch["opposing_pitcher_name"] = opp_pitcher_name
    pf = park_factor(context, meta)
    if pf is not None:
        patch["park_factor"] = pf
    return patch


# -------------------------------------------------------------------- helpers
def _knowledge(context) -> Optional[MLBPlayerKnowledge]:
    memory = context.get("memory")
    repo = getattr(memory, "mlb_players", None) if memory else None
    if repo is None:
        return None
    return MLBPlayerKnowledge(repo, context.get("mlb_stats_api"))


def team_strikeout_rate(context, team_id) -> Optional[float]:
    """The team's batter strikeout rate (K per PA) from the Stats API, or None.
    Reads via the normalizer-free accessor since it's a single cached call.
    Public: the game_book resolves both teams' K% once as shared substrate."""
    api = context.get("mlb_stats_api")
    if api is None or not team_id or not hasattr(api, "get_team_season_stats"):
        return None
    try:
        stats = api.get_team_season_stats(int(team_id))
    except Exception as exc:  # noqa: BLE001 — optional refinement
        log.info("mlb matchup: team stats for %s failed: %s", team_id, exc)
        return None
    if not isinstance(stats, dict):
        return None
    val = stats.get("bat_k_pct")
    try:
        return float(val) if val is not None else None
    except (TypeError, ValueError):
        return None


def _pitcher_rates(context, name, mlb_id, team_id):
    """``(hr9, k9, bb9)`` for the opposing starter from the id-keyed season
    line, or all-None. Reuses the player-knowledge resolver so a one-time name
    lookup is remembered."""
    api = context.get("mlb_stats_api")
    know = _knowledge(context)
    if know is None or api is None:
        return None, None, None
    resolved_id = know.resolve_id(name or "", mlb_id=mlb_id, team_id=team_id)
    if resolved_id is None:
        return None, None, None
    try:
        raw = api.get_pitcher_season_stats(resolved_id)
    except Exception as exc:  # noqa: BLE001 — optional refinement
        log.info("mlb matchup: opp pitcher stats id=%s failed: %s",
                 resolved_id, exc)
        return None, None, None
    if not isinstance(raw, dict):
        return None, None, None
    return raw.get("HR9"), raw.get("K9"), raw.get("BB9")


def park_factor(context, meta) -> Optional[float]:
    """The ballpark's HR factor for the resolved venue (or the home team's park),
    normalized to ~1.0. Tries the live pybaseball feed first, then falls back to
    the curated static table (which never goes dark) — so the HR / total-base
    models keep their environment even when the scraped source is blocked. None
    only when the park can't be resolved at all. Public: the game_book resolves
    the game's park factor once as shared substrate."""
    venue = meta.get("resolved_venue") or meta.get("venue")
    home = (meta.get("home_team_name") or meta.get("home_team")
            or meta.get("opponent_team_name"))
    if not venue and not home:
        return None
    live = _park_factor_from_source(context, venue, home)
    if live is not None:
        return live
    return park_hr_factor(home, venue)


def _park_factor_from_source(context, venue, home) -> Optional[float]:
    src = context.get("pybaseball_source")
    if src is None or not hasattr(src, "get_park_factors"):
        return None
    try:
        factors = src.get_park_factors()
    except Exception as exc:  # noqa: BLE001 — optional refinement
        log.info("mlb matchup: park factors failed: %s", exc)
        return None
    if not isinstance(factors, dict) or not factors:
        return None
    for key in (venue, home):
        if not key:
            continue
        val = factors.get(key) or factors.get(str(key))
        if val is None:
            # Case-insensitive contains match (venue names vary by feed).
            kl = str(key).lower()
            val = next((v for k, v in factors.items()
                        if kl in str(k).lower() or str(k).lower() in kl), None)
        if val is not None:
            try:
                return float(val)
            except (TypeError, ValueError):
                continue
    return None
