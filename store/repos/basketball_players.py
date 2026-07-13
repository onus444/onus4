"""Basketball player identity — who plays where, known per player.

One bounded context: every basketball player the engine has seen, keyed by
their ESPN athlete id, with display name, team, position, and availability
status. This is the sport's identity spine — settlement, injuries, usage
shift, and the feed all reference players through it. League-parameterized by
table (``wnba_players`` today, ``nba_players`` later) exactly like the thesis
ledger. Just SQL; name normalization is the caller's job (it passes name_key).
"""

from __future__ import annotations

from store.db import now_iso


class BasketballPlayerRepo:
    def __init__(self, db, table: str = "wnba_players") -> None:
        self._db = db
        self._t = table

    def upsert(self, player_id: int, name_key: str, display_name: str,
               team_id=None, position=None, status=None) -> None:
        """Insert or refresh one player's identity row. ``player_id`` (the ESPN
        athlete id) is the durable key; everything else is the latest known."""
        if not player_id or not name_key:
            return
        self._db.execute(
            f"INSERT INTO {self._t} "
            "(player_id, name_key, display_name, team_id, position, status, "
            " updated_at) VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(player_id) DO UPDATE SET "
            "name_key=excluded.name_key, display_name=excluded.display_name, "
            "team_id=excluded.team_id, position=excluded.position, "
            "status=excluded.status, updated_at=excluded.updated_at",
            (int(player_id), str(name_key), str(display_name or name_key),
             team_id, position, status, now_iso()))

    def get(self, player_id) -> dict | None:
        if not player_id:
            return None
        rows = self._db.query(
            f"SELECT * FROM {self._t} WHERE player_id=? LIMIT 1",
            (int(player_id),))
        return dict(rows[0]) if rows else None

    def by_name_key(self, name_key: str) -> dict | None:
        """Resolve a player by normalized name — the odds-record ⇄ identity
        join (books quote names, not ids). Latest-updated wins a collision."""
        if not name_key:
            return None
        rows = self._db.query(
            f"SELECT * FROM {self._t} WHERE name_key=? "
            "ORDER BY updated_at DESC LIMIT 1", (str(name_key),))
        return dict(rows[0]) if rows else None

    def for_team(self, team_id) -> list[dict]:
        if team_id is None:
            return []
        rows = self._db.query(
            f"SELECT * FROM {self._t} WHERE team_id=? ORDER BY display_name",
            (team_id,))
        return [dict(r) for r in rows]

    def count(self) -> int:
        return int(self._db.query(
            f"SELECT COUNT(*) AS c FROM {self._t}")[0]["c"])
