"""Persistent MLB player knowledge — identity crosswalk, stats cache, and injury
state. One bounded context: name_key ⇄ MLB player_id, plus the latest cached FIP/
ERA and last-known injury status for that player.

This is the durable complement to the live data sources: the MLB niche reads it
BEFORE hitting the network so a probable starter resolves to a stable player_id
(and a recent FIP) instantly and accumulates over time, instead of being
re-resolved — and frequently missed — from scratch every cycle. The repo holds
NO normalization or prediction logic; callers pass an already-normalized
``name_key`` (see ``niches/mlb/player_names.py``) so the store stays niche-
agnostic SQL.
"""

from __future__ import annotations

from typing import Optional

from store.db import now_iso


class MLBPlayerRepo:
    def __init__(self, db) -> None:
        self._db = db

    # --------------------------------------------------------------- reads
    def get_by_name(self, name_key: str) -> Optional[dict]:
        """The stored player row for a normalized name key, or None."""
        if not name_key:
            return None
        rows = self._db.query(
            "SELECT * FROM mlb_players WHERE name_key = ? LIMIT 1", (name_key,))
        return dict(rows[0]) if rows else None

    def get_by_mlb_id(self, mlb_id: int) -> Optional[dict]:
        if not mlb_id:
            return None
        rows = self._db.query(
            "SELECT * FROM mlb_players WHERE mlb_id = ? LIMIT 1", (int(mlb_id),))
        return dict(rows[0]) if rows else None

    def get_by_sportsdataio_id(self, sportsdataio_id) -> Optional[dict]:
        """The stored player for a SportsDataIO ``PlayerID``, or None — the
        reverse lookup that lets a SportsDataIO record attach to the same person
        the MLB Stats API already knows."""
        if not sportsdataio_id:
            return None
        rows = self._db.query(
            "SELECT * FROM mlb_players WHERE sportsdataio_id = ? LIMIT 1",
            (str(sportsdataio_id),))
        return dict(rows[0]) if rows else None

    def team_injuries(self, team_id: int) -> list[dict]:
        """Players with a non-null injury status last seen on ``team_id`` —
        the persisted fallback for when the live injury feed returns empty."""
        if not team_id:
            return []
        rows = self._db.query(
            "SELECT * FROM mlb_players WHERE team_id = ? "
            "AND injury_status IS NOT NULL", (int(team_id),))
        return [dict(r) for r in rows]

    # --------------------------------------------------------------- writes
    def upsert_identity(self, name_key: str, display_name: Optional[str] = None,
                        mlb_id: Optional[int] = None,
                        team_id: Optional[int] = None,
                        position: Optional[str] = None) -> None:
        """Record (or sharpen) a player's identity crosswalk. Existing stats and
        injury fields are preserved; only identity columns and ``last_seen_at``
        move. COALESCE keeps a previously-known id/team when this call omits it."""
        if not name_key:
            return
        self._db.execute(
            "INSERT INTO mlb_players "
            "(name_key, display_name, mlb_id, team_id, position, last_seen_at) "
            "VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(name_key) DO UPDATE SET "
            "display_name=COALESCE(excluded.display_name, "
            "mlb_players.display_name), "
            "mlb_id=COALESCE(excluded.mlb_id, mlb_players.mlb_id), "
            "team_id=COALESCE(excluded.team_id, mlb_players.team_id), "
            "position=COALESCE(excluded.position, mlb_players.position), "
            "last_seen_at=excluded.last_seen_at",
            (name_key, display_name, mlb_id, team_id, position, now_iso()))

    def link_external_ids(self, name_key: str,
                          sportsdataio_id: Optional[str] = None,
                          odds_api_name: Optional[str] = None,
                          fangraphs_id: Optional[str] = None,
                          mlb_id: Optional[int] = None,
                          display_name: Optional[str] = None) -> None:
        """Hang external provider keys off a player's row so the SAME person is
        recognized across feeds. ``mlb_id`` stays the identity hub; this only
        records the crosswalk. COALESCE preserves any key a later call omits, so
        partial knowledge accumulates instead of clobbering."""
        if not name_key:
            return
        self._db.execute(
            "INSERT INTO mlb_players "
            "(name_key, display_name, mlb_id, sportsdataio_id, odds_api_name, "
            "fangraphs_id, last_seen_at) VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(name_key) DO UPDATE SET "
            "display_name=COALESCE(excluded.display_name, "
            "mlb_players.display_name), "
            "mlb_id=COALESCE(excluded.mlb_id, mlb_players.mlb_id), "
            "sportsdataio_id=COALESCE(excluded.sportsdataio_id, "
            "mlb_players.sportsdataio_id), "
            "odds_api_name=COALESCE(excluded.odds_api_name, "
            "mlb_players.odds_api_name), "
            "fangraphs_id=COALESCE(excluded.fangraphs_id, "
            "mlb_players.fangraphs_id), "
            "last_seen_at=excluded.last_seen_at",
            (name_key, display_name, mlb_id, sportsdataio_id, odds_api_name,
             fangraphs_id, now_iso()))

    def upsert_stats(self, name_key: str, fip: Optional[float],
                     era: Optional[float], season: Optional[int],
                     mlb_id: Optional[int] = None) -> None:
        """Cache the latest season FIP/ERA for a player with a freshness stamp.
        The row is created if absent (so a stats-first write still works)."""
        if not name_key:
            return
        self._db.execute(
            "INSERT INTO mlb_players "
            "(name_key, mlb_id, fip, era, stats_season, stats_updated_at) "
            "VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(name_key) DO UPDATE SET "
            "mlb_id=COALESCE(excluded.mlb_id, mlb_players.mlb_id), "
            "fip=excluded.fip, era=excluded.era, "
            "stats_season=excluded.stats_season, "
            "stats_updated_at=excluded.stats_updated_at",
            (name_key, mlb_id, fip, era, season, now_iso()))

    def upsert_batting(self, name_key: str, bat_hr: Optional[int],
                       bat_h: Optional[int], bat_ab: Optional[int],
                       bat_pa: Optional[int], season: Optional[int],
                       mlb_id: Optional[int] = None,
                       display_name: Optional[str] = None) -> None:
        """Cache a hitter's latest season counting stats (HR, H, AB, PA) with a
        freshness stamp — the durable input the Phase 2 player-prop models turn
        into per-PA rates. Mirrors ``upsert_stats`` (pitcher FIP/ERA); the row is
        created if absent so a batting-first write still works, and identity
        columns are preserved via COALESCE."""
        if not name_key:
            return
        self._db.execute(
            "INSERT INTO mlb_players "
            "(name_key, display_name, mlb_id, bat_hr, bat_h, bat_ab, bat_pa, "
            "bat_stats_season, bat_stats_updated_at) VALUES (?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(name_key) DO UPDATE SET "
            "display_name=COALESCE(excluded.display_name, "
            "mlb_players.display_name), "
            "mlb_id=COALESCE(excluded.mlb_id, mlb_players.mlb_id), "
            "bat_hr=excluded.bat_hr, bat_h=excluded.bat_h, "
            "bat_ab=excluded.bat_ab, bat_pa=excluded.bat_pa, "
            "bat_stats_season=excluded.bat_stats_season, "
            "bat_stats_updated_at=excluded.bat_stats_updated_at",
            (name_key, display_name, mlb_id, bat_hr, bat_h, bat_ab, bat_pa,
             season, now_iso()))

    def set_injury(self, name_key: str, status: Optional[str],
                   detail: Optional[str] = None,
                   team_id: Optional[int] = None,
                   display_name: Optional[str] = None) -> None:
        """Persist a player's current injury status (``status=None`` clears it).
        Stamps ``injury_updated_at`` so a reader can judge freshness."""
        if not name_key:
            return
        self._db.execute(
            "INSERT INTO mlb_players "
            "(name_key, display_name, team_id, injury_status, injury_detail, "
            "injury_updated_at, last_seen_at) VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(name_key) DO UPDATE SET "
            "display_name=COALESCE(excluded.display_name, "
            "mlb_players.display_name), "
            "team_id=COALESCE(excluded.team_id, mlb_players.team_id), "
            "injury_status=excluded.injury_status, "
            "injury_detail=excluded.injury_detail, "
            "injury_updated_at=excluded.injury_updated_at, "
            "last_seen_at=excluded.last_seen_at",
            (name_key, display_name, team_id, status, detail, now_iso(),
             now_iso()))

    def purge_all(self) -> int:
        """Delete every stored player (identity, stats, injuries). The table is
        MLB-only (no niche column), so this is the player half of a full MLB
        wipe — afterwards the niche re-resolves and re-accumulates from scratch.
        Returns the number of rows removed."""
        n = self._db.query("SELECT COUNT(*) AS c FROM mlb_players")[0]["c"]
        self._db.execute("DELETE FROM mlb_players")
        return int(n)

    def clear_team_injuries(self, team_id: int, keep_name_keys=()) -> int:
        """Clear injury status for every player on ``team_id`` EXCEPT the given
        name keys — used when a fresh injury feed supersedes the stored set, so
        recovered players don't linger as stale injuries. Returns rows cleared."""
        if not team_id:
            return 0
        keep = tuple(k for k in keep_name_keys if k)
        where = "team_id=? AND injury_status IS NOT NULL"
        params: list = [int(team_id)]
        if keep:
            placeholders = ",".join("?" for _ in keep)
            where += f" AND name_key NOT IN ({placeholders})"
            params.extend(keep)
        # Count first (execute() returns no cursor/rowcount), then clear.
        n = self._db.query(
            f"SELECT COUNT(*) AS c FROM mlb_players WHERE {where}",
            tuple(params))[0]["c"]
        self._db.execute(
            f"UPDATE mlb_players SET injury_status=NULL, injury_detail=NULL, "
            f"injury_updated_at=? WHERE {where}",
            (now_iso(), *params))
        return int(n)
