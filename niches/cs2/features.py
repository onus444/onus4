"""CS2 feature engineering: market parsing + team form from match records."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Optional

from config import cfg_get


@dataclass
class TeamFeatures:
    team: str
    elo: float
    matches_played: int
    recent_score: float     # win rate over last N matches
    last_match_at: float


_VS_RE = re.compile(r"(.+?)\s+(?:vs\.?|versus|to beat|defeats?)\s+(.+?)(?:\?|$|\sat\s|\sin\s)",
                    re.IGNORECASE)


def parse_teams(title: str, es_cfg) -> Optional[tuple[str, str]]:
    roster: dict = cfg_get(es_cfg, "team_roster", {})
    m = _VS_RE.search(title)
    if not m:
        return None
    a = _lookup(m.group(1), roster)
    b = _lookup(m.group(2), roster)
    if a and b and a != b:
        return a, b
    return None


def _lookup(fragment: str, roster: dict) -> Optional[str]:
    frag = f" {fragment.strip().lower()} "
    for key, team in roster.items():
        if key.strip() in frag:
            return team
    return None


def resolve_teams(title: str, metadata: dict,
                  es_cfg) -> Optional[tuple[str, str]]:
    """Canonical (team_a, team_b) from discovery metadata first, then the title.
    Shared by the CS2 QuantModels so team resolution lives in one place."""
    metadata = metadata or {}
    if metadata.get("team_a") and metadata.get("team_b"):
        synthetic = f"{metadata['team_a']} vs {metadata['team_b']}"
        teams = parse_teams(synthetic, es_cfg)
        if teams is not None:
            return teams
        return metadata["team_a"], metadata["team_b"]
    return parse_teams(title, es_cfg)


def team_form(team: str, matches: list[dict], n: int) -> TeamFeatures | None:
    """Recent win rate; ratings come from the Elo fit in model.py."""
    mine = [m for m in matches if team in (m.get("team_a"), m.get("team_b"))]
    if not mine:
        return None
    mine.sort(key=lambda m: m.get("played_at", 0), reverse=True)
    recent = mine[:n]
    wins = sum(1 for m in recent if m.get("winner") == team)
    return TeamFeatures(
        team=team,
        elo=0.0,    # filled in by the model after the Elo fit
        matches_played=len(mine),
        recent_score=wins / len(recent),
        last_match_at=mine[0].get("played_at", time.time()),
    )
