"""Player-handle crosswalk: the cached resolution from a display name to a
canonical platform handle (plus ratings), including negative-cache entries and
the titled-player bootstrap rows. One bounded context — name ⇄ handle identity."""

from __future__ import annotations

from typing import Optional

from store.db import now_iso


class PlayerHandleRepo:
    def __init__(self, db) -> None:
        self._db = db

    def get_player_handle(self, display_name: str) -> Optional[dict]:
        """Cached resolution for a display name, or None if never looked up.
        A row with handle IS NULL is a NEGATIVE cache entry (we tried and
        failed); the resolver decides when that's stale enough to retry."""
        if not display_name:
            return None
        rows = self._db.query(
            "SELECT * FROM player_handles WHERE LOWER(display_name)=LOWER(?) "
            "LIMIT 1", (display_name,))
        return dict(rows[0]) if rows else None

    def set_player_handle(self, display_name: str, handle: Optional[str],
                          platform: Optional[str] = None,
                          blitz_rating: Optional[int] = None,
                          rapid_rating: Optional[int] = None,
                          classical_rating: Optional[int] = None,
                          fail_count: int = 0) -> None:
        """Persist (or refresh) a resolution. ``handle=None`` writes a negative
        cache entry. Keyed by display_name so a player sharpens in place."""
        if not display_name:
            return
        self._db.execute(
            "INSERT INTO player_handles "
            "(display_name, handle, platform, blitz_rating, rapid_rating, "
            "classical_rating, last_verified_at, fail_count) "
            "VALUES (?,?,?,?,?,?,?,?) "
            "ON CONFLICT(display_name) DO UPDATE SET "
            "handle=excluded.handle, platform=excluded.platform, "
            "blitz_rating=excluded.blitz_rating, rapid_rating=excluded.rapid_rating, "
            "classical_rating=excluded.classical_rating, "
            "last_verified_at=excluded.last_verified_at, "
            "fail_count=excluded.fail_count",
            (display_name, handle, platform, blitz_rating, rapid_rating,
             classical_rating, now_iso(), int(fail_count)))

    def find_titled_handle_by_fuzzy_name(self, normalized: str
                                         ) -> Optional[dict]:
        """PlayerResolver v2 step 2: find a cached TITLED player whose handle or
        display_name fuzzy-matches ``normalized`` (already lowercased, diacritic-
        stripped). Restricted to elite rows — ``is_titled=1`` OR any rating
        >= 2200 — so a display name can never fuzzy-match a random low-rated
        handle. Returns the best resolution dict, or None.

        Matching, strongest signal first: handle == collapsed full name >
        collapsed full name is a substring of the handle/display_name >
        the handle ends with the surname > surname substring."""
        if not normalized:
            return None
        collapsed = normalized.replace(" ", "").replace(".", "")
        tokens = [t for t in normalized.replace(".", " ").split() if len(t) > 1]
        surname = tokens[-1] if tokens else collapsed
        rows = self._db.query(
            "SELECT * FROM player_handles WHERE handle IS NOT NULL AND "
            "(COALESCE(is_titled,0)=1 OR COALESCE(blitz_rating,0)>=2200 OR "
            "COALESCE(rapid_rating,0)>=2200 OR COALESCE(classical_rating,0)>=2200)"
            " AND (LOWER(handle)=? OR LOWER(handle) LIKE ? OR "
            "LOWER(display_name) LIKE ?)",
            (collapsed, f"%{surname}%", f"%{surname}%"))
        if not rows:
            return None

        def score(r) -> tuple:
            h = (r["handle"] or "").lower()
            dn = (r["display_name"] or "").lower().replace(" ", "")
            if collapsed and h == collapsed:
                return (0, 0)
            if collapsed and collapsed in h:
                return (1, len(h))
            if collapsed and collapsed in dn:
                return (1, len(dn))
            if surname and h.endswith(surname):
                return (2, len(h))
            return (3, len(h))

        best = min(rows, key=score)
        return {
            "handle": best["handle"],
            "platform": best["platform"],
            "blitz_rating": best["blitz_rating"],
            "rapid_rating": best["rapid_rating"],
            "classical_rating": best["classical_rating"],
            "canonical_handle": best["handle"],
        }

    def upsert_player_handle_alias(self, display_name: str, handle: str,
                                   platform: Optional[str] = None,
                                   blitz_rating: Optional[int] = None,
                                   rapid_rating: Optional[int] = None,
                                   classical_rating: Optional[int] = None,
                                   canonical_handle: Optional[str] = None,
                                   is_titled: Optional[bool] = None) -> None:
        """Record that ``display_name`` maps to a canonical ``handle`` (plus the
        ratings we resolved), so a future exact lookup of this display name is an
        instant cache hit. ``canonical_handle`` links the alias row back to the
        canonical row; it defaults to ``handle``. Idempotent — sharpens in
        place."""
        if not display_name or not handle:
            return
        titled_val = None if is_titled is None else (1 if is_titled else 0)
        self._db.execute(
            "INSERT INTO player_handles "
            "(display_name, handle, platform, blitz_rating, rapid_rating, "
            "classical_rating, last_verified_at, fail_count, canonical_handle, "
            "is_titled) VALUES (?,?,?,?,?,?,?,0,?,?) "
            "ON CONFLICT(display_name) DO UPDATE SET handle=excluded.handle, "
            "platform=excluded.platform, blitz_rating=excluded.blitz_rating, "
            "rapid_rating=excluded.rapid_rating, "
            "classical_rating=excluded.classical_rating, "
            "last_verified_at=excluded.last_verified_at, fail_count=0, "
            "canonical_handle=excluded.canonical_handle, "
            "is_titled=COALESCE(excluded.is_titled, player_handles.is_titled)",
            (display_name, handle, platform, blitz_rating, rapid_rating,
             classical_rating, now_iso(), canonical_handle or handle,
             titled_val))

    def upsert_player_handle_negative_cache(self, display_name: str,
                                            fail_count: int = 1) -> None:
        """Mark ``display_name`` as 'tried, failed' so the resolver doesn't
        re-hammer a dead lookup every cycle. Writes a NULL-handle row with the
        given ``fail_count`` and stamps ``last_failed_at``."""
        if not display_name:
            return
        now = now_iso()
        self._db.execute(
            "INSERT INTO player_handles "
            "(display_name, handle, platform, blitz_rating, rapid_rating, "
            "classical_rating, last_verified_at, fail_count, last_failed_at) "
            "VALUES (?,NULL,NULL,NULL,NULL,NULL,?,?,?) "
            "ON CONFLICT(display_name) DO UPDATE SET handle=NULL, "
            "last_verified_at=excluded.last_verified_at, "
            "fail_count=excluded.fail_count, "
            "last_failed_at=excluded.last_failed_at",
            (display_name, now, int(fail_count), now))

    def search_player_handles(self, fragment: str, limit: int = 5
                              ) -> list[dict]:
        """Resolved handles whose display name contains ``fragment`` (a surname,
        say). The fallback when an exact name lookup misses but a titled-player
        with that surname is already in the crosswalk."""
        if not fragment:
            return []
        rows = self._db.query(
            "SELECT * FROM player_handles WHERE handle IS NOT NULL AND "
            "LOWER(display_name) LIKE ? LIMIT ?",
            (f"%{fragment.lower()}%", int(max(1, limit))))
        return [dict(r) for r in rows]

    def player_handle_count(self) -> int:
        """How many resolved (non-negative) handles we hold — used to decide
        whether the titled-player bootstrap has already run."""
        rows = self._db.query(
            "SELECT COUNT(*) AS n FROM player_handles WHERE handle IS NOT NULL")
        return int(rows[0]["n"]) if rows else 0

    def list_attempted_player_handles(self) -> list[str]:
        """Every handle we've already attempted — resolved OR negative-cached.
        Returns the stored display_name keys."""
        rows = self._db.query("SELECT display_name FROM player_handles")
        return [r["display_name"] for r in rows]

    def upsert_player_handle(self, handle: str, stats: list[dict]) -> None:
        """Insert or replace a successful handle resolution discovered via the
        titled-player bootstrap. ``stats`` is the list of per-time-control rating
        records from ``ChessComSource.get_player_stats``. Marks the row
        ``is_titled=1`` and records ``total_games`` for the resolver's
        elite-credibility check."""
        if not handle:
            return
        ratings = {r.get("time_control"): r.get("rating")
                   for r in (stats or []) if r.get("rating") is not None}
        total_games = sum(int(r.get("games") or 0)
                          for r in (stats or [])
                          if r.get("rating") is not None) or None
        self._db.execute(
            "INSERT INTO player_handles "
            "(display_name, handle, platform, blitz_rating, rapid_rating, "
            "classical_rating, last_verified_at, fail_count, is_titled, "
            "total_games, canonical_handle) VALUES (?,?,?,?,?,?,?,0,1,?,?) "
            "ON CONFLICT(display_name) DO UPDATE SET handle=excluded.handle, "
            "platform=excluded.platform, blitz_rating=excluded.blitz_rating, "
            "rapid_rating=excluded.rapid_rating, "
            "classical_rating=excluded.classical_rating, "
            "last_verified_at=excluded.last_verified_at, "
            "is_titled=1, total_games=excluded.total_games, "
            "canonical_handle=excluded.canonical_handle",
            (handle, handle, "chesscom", ratings.get("blitz"),
             ratings.get("rapid"), ratings.get("classical"), now_iso(),
             total_games, handle))

    def upsert_player_handle_failure(self, handle: str, reason: str) -> None:
        """Negative-cache a handle whose fetch failed. Stored with NULL ratings
        but a real display_name key, so ``list_attempted_player_handles`` picks
        it up and the resume sweep skips it next startup."""
        if not handle:
            return
        self._db.execute(
            "INSERT INTO player_handles "
            "(display_name, handle, platform, blitz_rating, rapid_rating, "
            "classical_rating, last_verified_at, fail_count, last_error) "
            "VALUES (?,?,?,NULL,NULL,NULL,?,1,?) "
            "ON CONFLICT(display_name) DO UPDATE SET "
            "fail_count = fail_count + 1, "
            "last_verified_at = excluded.last_verified_at, "
            "last_error = excluded.last_error",
            (handle, handle, "chesscom", now_iso(), str(reason)[:200]))

    def get_rating_for_handle(self, handle: str) -> Optional[int]:
        """Blitz rating for a stored handle (the bootstrap keys some rows by
        handle). Used to backfill rating_at_event when TT standings omit it."""
        if not handle:
            return None
        rows = self._db.query(
            "SELECT blitz_rating FROM player_handles WHERE LOWER(handle)=LOWER(?) "
            "AND blitz_rating IS NOT NULL LIMIT 1", (handle,))
        return int(rows[0]["blitz_rating"]) if rows else None
