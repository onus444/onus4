"""Normalizer for the PandaScore (esports) source.

Built for completeness so the cs2 niche can adopt the canonical contract later.
PandaScore exposes match records rather than season team-stat lines, so a
season ``TeamStats`` is not derivable from it today; this normalizer therefore
reports an explicit, structured empty reason instead of fabricating one. (cs2
model rewiring is intentionally out of scope for this sprint, and the source is
disabled by default.)
"""

from __future__ import annotations

from data_normalization.canonical_shapes import TeamStats


class PandaScoreNormalizer:
    """Wraps ``PandaScoreSource`` and returns canonical shapes."""

    source_name = "pandascore"

    def __init__(self, source) -> None:
        self.source = source

    def get_team_stats(self, team_id, season: int | None = None) -> TeamStats:
        q = {"team_id": team_id, "season": season}
        tid = str(team_id) if team_id is not None else None
        if self.source is None:
            return TeamStats.empty(self.source_name, "disabled",
                                   "pandascore source not registered", q,
                                   team_id=tid, season=season)
        return TeamStats.empty(
            self.source_name, "source_returned_empty",
            "pandascore exposes match records, not season team stats", q,
            team_id=tid, season=season)
