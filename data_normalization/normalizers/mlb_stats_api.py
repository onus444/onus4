"""Normalizer for the MLB Stats API source.

Maps ``MLBStatsAPISource`` return shapes into canonical ``TeamStats`` /
``PlayerStats``. Knows the source's dict keys (runs_scored, era, ERA, ...) so the
MLB niche models don't have to.
"""

from __future__ import annotations

from data_normalization.canonical_shapes import (CanonicalMeta, PlayerStats,
                                                  TeamStats)


class MLBStatsAPINormalizer:
    """Wraps ``MLBStatsAPISource`` and returns canonical shapes."""

    source_name = "mlb_stats_api"

    def __init__(self, source) -> None:
        self.source = source

    def get_team_stats(self, team_id, season: int | None = None) -> TeamStats:
        """Canonical season team stats. Distinguishes a genuinely empty season
        (``season_no_data_yet``) from a source outage / empty payload."""
        q = {"team_id": team_id, "season": season}
        tid = str(team_id) if team_id is not None else None
        if self.source is None:
            return TeamStats.empty(self.source_name, "disabled",
                                   "mlb_stats_api source not registered", q,
                                   team_id=tid, season=season)
        try:
            raw = self.source.get_team_season_stats(team_id, season)
        except Exception as exc:  # noqa: BLE001 — a source failure is a state
            return TeamStats.empty(self.source_name, "source_unavailable",
                                   str(exc)[:200], q, team_id=tid, season=season)
        if not isinstance(raw, dict) or not raw:
            return TeamStats.empty(self.source_name, "source_returned_empty",
                                   f"raw type: {type(raw).__name__}", q,
                                   team_id=tid, season=season)

        runs_scored = raw.get("runs_scored")
        runs_allowed = raw.get("runs_allowed")
        games_played = raw.get("games_played") or 0
        season_out = raw.get("season", season)

        if runs_scored is None and runs_allowed is None:
            # No stat blocks came back. Zero games => the season hasn't produced
            # data yet; otherwise the payload was present but unusable.
            reason = "season_no_data_yet" if not games_played \
                else "source_returned_empty"
            return TeamStats.empty(self.source_name, reason,
                                   f"games_played={games_played}, no run totals",
                                   q, team_id=tid, season=season_out)

        return TeamStats(
            team_id=tid,
            team_name=raw.get("team_name"),
            season=season_out,
            games_played=games_played,
            wins=raw.get("wins"),
            losses=raw.get("losses"),
            win_pct=raw.get("win_pct"),
            points_scored=runs_scored,
            points_allowed=runs_allowed,
            extras={
                "ops": raw.get("ops"),
                "era": raw.get("era"),
                "recent_form_last_10": raw.get("recent_form_last_10"),
                "home_record": raw.get("home_record"),
                "away_record": raw.get("away_record"),
            },
            meta=CanonicalMeta.ok(self.source_name, q),
        )

    def get_pitcher_stats(self, player_id, season: int | None = None
                          ) -> PlayerStats:
        """Canonical starter season stats (ERA/WHIP/IP/K/BB in ``extras``).
        ``entity_not_found`` when no probable pitcher / lookup miss."""
        q = {"player_id": player_id, "season": season}
        pid = str(player_id) if player_id is not None else None
        if self.source is None:
            return PlayerStats.empty(self.source_name, "disabled",
                                     "mlb_stats_api source not registered", q,
                                     player_id=pid, season=season)
        if not player_id:
            return PlayerStats.empty(self.source_name, "entity_not_found",
                                     "no player id given", q, season=season)
        try:
            raw = self.source.get_pitcher_season_stats(player_id, season)
        except Exception as exc:  # noqa: BLE001
            return PlayerStats.empty(self.source_name, "source_unavailable",
                                     str(exc)[:200], q, player_id=pid,
                                     season=season)
        if not isinstance(raw, dict) or not raw:
            return PlayerStats.empty(self.source_name, "entity_not_found",
                                     "no pitcher stats returned", q,
                                     player_id=pid, season=season)
        return PlayerStats(
            player_id=pid,
            season=raw.get("season", season),
            extras={
                "ERA": raw.get("ERA"),
                "WHIP": raw.get("WHIP"),
                "FIP": raw.get("FIP"),
                "IP": raw.get("IP"),
                "K": raw.get("K"),
                "BB": raw.get("BB"),
                "HR": raw.get("HR"),
                "HR9": raw.get("HR9"),
            },
            meta=CanonicalMeta.ok(self.source_name, q),
        )

    def get_batter_stats(self, player_id, season: int | None = None
                         ) -> PlayerStats:
        """Canonical hitter season stats (HR/H/AB/PA/AVG/OBP/SLG in ``extras``)
        for the Phase 2 player-prop models. ``entity_not_found`` when no player
        id / lookup miss, so the prop model abstains rather than guessing."""
        q = {"player_id": player_id, "season": season}
        pid = str(player_id) if player_id is not None else None
        if self.source is None:
            return PlayerStats.empty(self.source_name, "disabled",
                                     "mlb_stats_api source not registered", q,
                                     player_id=pid, season=season)
        if not player_id:
            return PlayerStats.empty(self.source_name, "entity_not_found",
                                     "no player id given", q, season=season)
        try:
            raw = self.source.get_batter_season_stats(player_id, season)
        except Exception as exc:  # noqa: BLE001
            return PlayerStats.empty(self.source_name, "source_unavailable",
                                     str(exc)[:200], q, player_id=pid,
                                     season=season)
        if not isinstance(raw, dict) or not raw:
            return PlayerStats.empty(self.source_name, "entity_not_found",
                                     "no batter stats returned", q,
                                     player_id=pid, season=season)
        return PlayerStats(
            player_id=pid,
            season=raw.get("season", season),
            extras={
                "HR": raw.get("HR"),
                "H": raw.get("H"),
                "AB": raw.get("AB"),
                "PA": raw.get("PA"),
                "AVG": raw.get("AVG"),
                "OBP": raw.get("OBP"),
                "SLG": raw.get("SLG"),
            },
            meta=CanonicalMeta.ok(self.source_name, q),
        )
