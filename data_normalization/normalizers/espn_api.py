"""Normalizer for the ESPN API source.

Maps ``ESPNSource.get_team_injuries`` into a canonical ``InjuryReport``.
"""

from __future__ import annotations

from data_normalization.canonical_shapes import CanonicalMeta, InjuryReport


class ESPNAPINormalizer:
    """Wraps ``ESPNSource`` and returns canonical ``InjuryReport``."""

    source_name = "espn_api"

    def __init__(self, source) -> None:
        self.source = source

    def get_injuries(self, espn_team_id) -> InjuryReport:
        """Current injuries for an ESPN team id as a canonical ``InjuryReport``.
        An empty list is a valid, non-error 'no reported injuries' state but is
        surfaced as ``source_returned_empty`` so a consumer can tell it apart
        from a populated report."""
        q = {"espn_team_id": espn_team_id}
        tid = str(espn_team_id) if espn_team_id is not None else None
        if self.source is None:
            return InjuryReport.empty(self.source_name, "disabled",
                                      "espn_api source not registered", q,
                                      team_id=tid)
        if not espn_team_id:
            return InjuryReport.empty(self.source_name, "entity_not_found",
                                      "no espn_team_id given", q)
        try:
            raw = self.source.get_team_injuries(espn_team_id)
        except Exception as exc:  # noqa: BLE001
            return InjuryReport.empty(self.source_name, "source_unavailable",
                                      str(exc)[:200], q, team_id=tid)
        raw = raw or []
        if not raw:
            return InjuryReport.empty(self.source_name, "source_returned_empty",
                                      "no injuries reported", q, team_id=tid)
        return InjuryReport(
            team_id=tid,
            injuries=list(raw),
            meta=CanonicalMeta.ok(self.source_name, q),
        )
