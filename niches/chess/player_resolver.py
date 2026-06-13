"""Player resolver — chess display name → verified site handle crosswalk.

The chess AI's #1 recurring complaint is that "Wesley So" defaults to a 1500
placeholder because his display name doesn't map directly to a Lichess handle.
This resolver intersects multiple free public sources and caches everything
(positive AND negative) so the bot fulfills, itself, the FIDE→handle crosswalk
wishlist item it kept posting to the operator.

Resolution strategy on a name lookup:
  1. memory.get_player_handle(display_name) — cache hit ends immediately
     (a negative cache entry inside the retry window also ends it, as a miss).
  2. Try Lichess /api/user/{normalized} variants (lastname, collapsed name).
  3. Try Chess.com /pub/player/{normalized} variants.
  4. Search the already-resolved crosswalk for a surname match (the bootstrap
     populates thousands of titled players; this catches the long tail).
  5. If found: persist (handle, platform, ratings, last_verified_at).
  6. If all fail: persist a NEGATIVE cache entry (fail_count++), so we don't
     re-hammer dead lookups every cycle.
"""

from __future__ import annotations

import logging
import time

from config import cfg_get
from niches.chess.features import candidate_usernames

log = logging.getLogger(__name__)


def _ratings_by_tc(records: list[dict]) -> dict[str, int]:
    """Pull {time_control: rating} from a source's normalized player records."""
    out: dict[str, int] = {}
    for r in records:
        tc = r.get("time_control")
        rating = r.get("rating")
        if tc and rating is not None:
            try:
                out[tc] = int(rating)
            except (TypeError, ValueError):
                continue
    return out


class PlayerResolver:
    """Resolves chess display names to verified Lichess/Chess.com handles."""

    def __init__(self, memory=None, lichess=None, chesscom=None,
                 config=None, roster=None) -> None:
        self.memory = memory
        self.lichess = lichess
        self.chesscom = chesscom
        self.config = config
        # Curated display-name fragment → handle map (ChessConfig.player_roster).
        # Consulted first: a known elite player resolves to their verified
        # handle without guessing usernames.
        self.roster = dict(roster or {})
        # Days to wait before retrying a name that previously failed to resolve.
        self.negative_ttl_days = cfg_get(config,
                                         "player_resolver_negative_ttl_days", 7)

    # ------------------------------------------------------------------ API
    def resolve(self, display_name: str) -> dict | None:
        """Return {handle, platform, blitz_rating, rapid_rating,
        classical_rating} or None. Caches every verdict in memory."""
        if not display_name or not display_name.strip():
            return None
        name = display_name.strip()

        cached = self._cache_lookup(name)
        if cached is not None:
            # ("hit", resolution) or ("negative", None) when inside retry window.
            kind, payload = cached
            if kind == "hit":
                return payload
            if kind == "negative":
                return None
            # kind == "stale" → fall through and re-resolve.

        prior_fail = 0
        if self.memory is not None:
            row = self.memory.get_player_handle(name)
            if row is not None:
                prior_fail = int(row.get("fail_count", 0) or 0)

        resolution = (self._try_source(self.lichess, "lichess", name)
                      or self._try_source(self.chesscom, "chesscom", name)
                      or self._surname_search(name))
        if resolution is not None:
            self._persist_positive(name, resolution)
            return resolution

        self._persist_negative(name, prior_fail + 1)
        return None

    def blitz_rating(self, display_name: str) -> int | None:
        """Convenience: the blitz rating for a resolved player, or None."""
        res = self.resolve(display_name)
        return res.get("blitz_rating") if res else None

    # ----------------------------------------------------------- internals
    def _cache_lookup(self, name: str):
        if self.memory is None:
            return None
        row = self.memory.get_player_handle(name)
        if row is None:
            return None
        if row.get("handle"):
            return ("hit", self._resolution_from_row(row))
        # Negative cache entry — honor the retry window.
        if self._negative_is_fresh(row.get("last_verified_at", "")):
            return ("negative", None)
        return ("stale", None)

    def _negative_is_fresh(self, last_verified_at: str) -> bool:
        if not last_verified_at:
            return False
        try:
            ts = time.mktime(time.strptime(last_verified_at,
                                           "%Y-%m-%dT%H:%M:%SZ"))
            ts -= time.timezone
        except (ValueError, TypeError):
            return False
        age_days = (time.time() - ts) / 86400.0
        return age_days < self.negative_ttl_days

    @staticmethod
    def _resolution_from_row(row: dict) -> dict:
        return {
            "handle": row.get("handle"),
            "platform": row.get("platform"),
            "blitz_rating": row.get("blitz_rating"),
            "rapid_rating": row.get("rapid_rating"),
            "classical_rating": row.get("classical_rating"),
        }

    def _candidates(self, name: str) -> list[str]:
        """Username variants to try, best first: the curated roster handle for a
        known player, then lastname / collapsed full name (from
        features.candidate_usernames) plus lowercased no-space forms."""
        cands: list[str] = []
        frag = name.strip().lower()
        for key, handle in self.roster.items():
            if key in frag and handle not in cands:
                cands.append(handle)
        for c in candidate_usernames(name):
            if c not in cands:
                cands.append(c)
        collapsed = name.strip().replace(" ", "").replace(".", "")
        for extra in (collapsed, collapsed.lower()):
            if extra and extra not in cands:
                cands.append(extra)
        return cands

    def _try_source(self, source, platform: str, name: str) -> dict | None:
        if source is None:
            return None
        for username in self._candidates(name):
            try:
                records = source.get({"kind": "player", "username": username})
            except Exception as exc:  # noqa: BLE001 — a dead lookup ≠ a crash
                log.info("resolver: %s lookup of %r failed: %s",
                         platform, username, exc)
                continue
            # The source must actually know this username (records present and
            # at least one rating returned).
            ratings = _ratings_by_tc(records)
            if not ratings:
                continue
            return {
                "handle": username,
                "platform": platform,
                "blitz_rating": ratings.get("blitz"),
                "rapid_rating": ratings.get("rapid"),
                "classical_rating": ratings.get("classical"),
            }
        return None

    def _surname_search(self, name: str) -> dict | None:
        """Last resort: a surname already present in the bootstrapped crosswalk."""
        if self.memory is None:
            return None
        words = [w for w in name.split() if len(w) > 2]
        surname = words[-1] if words else name
        for row in self.memory.search_player_handles(surname):
            return self._resolution_from_row(row)
        return None

    def _persist_positive(self, name: str, resolution: dict) -> None:
        if self.memory is None:
            return
        try:
            self.memory.set_player_handle(
                name, handle=resolution.get("handle"),
                platform=resolution.get("platform"),
                blitz_rating=resolution.get("blitz_rating"),
                rapid_rating=resolution.get("rapid_rating"),
                classical_rating=resolution.get("classical_rating"),
                fail_count=0)
        except Exception:  # noqa: BLE001 — caching is best-effort
            log.exception("resolver: persist positive failed for %r", name)

    def _persist_negative(self, name: str, fail_count: int) -> None:
        if self.memory is None:
            return
        try:
            self.memory.set_player_handle(name, handle=None,
                                          fail_count=fail_count)
        except Exception:  # noqa: BLE001
            log.exception("resolver: persist negative failed for %r", name)
