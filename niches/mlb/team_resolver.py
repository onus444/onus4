"""MLB team resolver — display name / Kalshi short code → MLB Stats API team.

Parallel to the chess PlayerResolver, but far simpler: MLB is a closed universe
of exactly 30 teams, so the curated ``KNOWN_TEAMS`` crosswalk (full names,
abbreviations, Kalshi short codes, and the nicknames headlines actually use) is
COMPLETE. It resolves every team instantly, offline, and unambiguously — there is
no provisional-stub-account hazard like chess had, so no credibility gate and no
persistent cache layer are needed for a 30-row static map.

Resolution order:
  1. Curated alias map (KNOWN_TEAMS) — fast, exact, covers the whole league.
  2. Live MLB Stats API team lookup — a safety net for relocations / renames the
     curated map hasn't caught up to yet.
  3. None — never fabricate a team. The model abstains on an unresolved subject,
     which is strictly better than pricing the wrong team.
"""

from __future__ import annotations

import logging

from niches.mlb.known_teams import SHORT_BY_ID, known_team

log = logging.getLogger(__name__)


class MLBTeamResolver:
    """Resolves MLB team identifiers to ``{team_id, canonical_name,
    kalshi_short}`` records, or None when unresolvable."""

    def __init__(self, memory=None, mlb_api=None) -> None:
        self.memory = memory
        self.mlb_api = mlb_api

    def resolve(self, identifier: str) -> dict | None:
        """Resolve a display name, abbreviation, nickname, or Kalshi short code
        to a team record. Returns None (never a fabricated team) when nothing
        matches."""
        if not identifier or not str(identifier).strip():
            return None
        name = str(identifier).strip()

        curated = known_team(name)
        if curated is not None:
            team_id, canonical, short = curated
            return {"team_id": team_id, "canonical_name": canonical,
                    "kalshi_short": short, "source": "curated"}

        live = self._live_lookup(name)
        if live is not None:
            return live

        log.info("mlb: could not resolve team %r — model will abstain", name)
        return None

    def _live_lookup(self, name: str) -> dict | None:
        """Safety net: ask the MLB Stats API to look the team up. Used only when
        the curated map misses (a rename/relocation not yet reflected here)."""
        if self.mlb_api is None or not hasattr(self.mlb_api, "get_team_by_name"):
            return None
        try:
            team = self.mlb_api.get_team_by_name(name)
        except Exception as exc:  # noqa: BLE001 — a dead lookup ≠ a crash
            log.info("mlb: live team lookup of %r failed: %s", name, exc)
            return None
        if not team or team.get("team_id") is None:
            return None
        team_id = team.get("team_id")
        return {
            "team_id": team_id,
            "canonical_name": team.get("name"),
            "kalshi_short": (team.get("abbreviation")
                             or SHORT_BY_ID.get(team_id, "")),
            "source": "stats_api",
        }
