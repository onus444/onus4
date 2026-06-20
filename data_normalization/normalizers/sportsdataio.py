"""Normalizer for the gated SportsDataIO source.

Exposes ONLY the real, non-scrambled identity feeds (teams, players) as clean
records for the cross-source identity crosswalk. It deliberately offers no
numeric-stat accessor: the free trial scrambles those values, and the source
blocks them upstream, so there is intentionally nothing here that could leak a
scrambled number into a model.
"""

from __future__ import annotations

from data_normalization.canonical_shapes import CanonicalMeta


class SportsDataIONormalizer:
    source_name = "sportsdataio"

    def __init__(self, source) -> None:
        self.source = source

    def get_team_identities(self) -> tuple[list[dict], CanonicalMeta]:
        """Real team identity records (TeamID/Key/City/Name), or an empty list
        with the reason when the source is gated/disabled."""
        return self._identity("teams")

    def get_player_identities(self) -> tuple[list[dict], CanonicalMeta]:
        """Real player identity records (PlayerID/name/team/position)."""
        return self._identity("players")

    # ----------------------------------------------------------- internals
    def _identity(self, kind: str) -> tuple[list[dict], CanonicalMeta]:
        q = {"kind": kind}
        if self.source is None:
            return [], CanonicalMeta.empty(self.source_name, "disabled",
                                           "source not registered", q)
        try:
            records = self.source.get(q)
        except Exception as exc:  # noqa: BLE001
            return [], CanonicalMeta.empty(self.source_name,
                                           "source_unavailable",
                                           str(exc)[:200], q)
        if not records:
            return [], CanonicalMeta.empty(self.source_name, "disabled",
                                           "gated or empty", q)
        return records, CanonicalMeta.ok(self.source_name, q)
