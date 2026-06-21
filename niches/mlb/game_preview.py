"""The light per-game 'early read' — resolved at wake, shown until the thesis.

Single responsibility: for ONE game, resolve the CHEAP, high-signal context a
bit at a time so the dashboard has something useful the moment the bot comes on,
hours before first pitch — both probable starters' season form (K/9, HR/9, ERA,
FIP) and each team's record/OPS/K%, plus the park. It deliberately skips the
heavy work (lineups, per-batter rates) that the game_book + thesis generator do
in the ~60-minute window; the thesis later supersedes this read in the same card.

Best-effort: any unresolved piece degrades to None, never a crash. Holds no prop
math and no Kalshi/thesis concepts — it only gathers a light snapshot.
"""

from __future__ import annotations

import logging

from niches.mlb.matchup import park_factor
from niches.mlb.player_knowledge import MLBPlayerKnowledge

log = logging.getLogger(__name__)


def build_game_preview(game: dict, context: dict) -> dict:
    """A light, JSON-able early read for ``game`` (a slate game dict). Resolves
    both starters' season form, each team's record context, and the park — no
    lineup fetch. Never raises."""
    game = game or {}
    know = _knowledge(context)
    away_name = game.get("probable_pitcher_away") or game.get("away_pitcher")
    home_name = game.get("probable_pitcher_home") or game.get("home_pitcher")

    meta = {"venue": game.get("venue"), "home_team": game.get("home_team")}
    return {
        "game_pk": game.get("game_id") or game.get("game_pk"),
        "away_team": game.get("away_team"),
        "home_team": game.get("home_team"),
        "away_starter": _starter(know, away_name),
        "home_starter": _starter(know, home_name),
        "away_form": _team_form(context, game.get("away_id")),
        "home_form": _team_form(context, game.get("home_id")),
        "park_factor": _safe(lambda: park_factor(context, meta)),
    }


# ------------------------------------------------------------------ internals
def _knowledge(context) -> MLBPlayerKnowledge | None:
    memory = context.get("memory") if context else None
    repo = getattr(memory, "mlb_players", None) if memory else None
    if repo is None:
        return None
    return MLBPlayerKnowledge(repo, context.get("mlb_stats_api"))


def _starter(know, name) -> dict:
    """A probable starter's light season line (name + K/9, HR/9, ERA, FIP)."""
    if know is None or not name:
        return {"name": name or None}
    form = _safe(lambda: know.pitcher_form(name)) or {}
    return {"name": name, "k9": form.get("k9"), "hr9": form.get("hr9"),
            "era": form.get("era"), "fip": form.get("fip")}


def _team_form(context, team_id) -> dict:
    """A team's record context: win%, OPS, ERA, K%, recent form."""
    api = context.get("mlb_stats_api") if context else None
    if api is None or not team_id \
            or not hasattr(api, "get_team_season_stats"):
        return {}
    stats = _safe(lambda: api.get_team_season_stats(int(team_id))) or {}
    if not isinstance(stats, dict):
        return {}
    return {k: stats.get(k) for k in
            ("win_pct", "ops", "era", "bat_k_pct", "recent_form_last_10")}


def _safe(fn):
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 — the early read is best-effort
        log.info("mlb game_preview: resolution step failed: %s", exc)
        return None
