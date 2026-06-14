"""Player resolver — chess display name → verified site handle crosswalk.

v2 (chess_player_resolver_v2): the v1 resolver accepted the FIRST Chess.com
account that returned 200 OK for any username variant — even a 1-game
provisional stub. That is how "Sam Sevian" matched a 600-rated stub instead of
the GM ``samsevian``, and every chess prediction then fought bad quant inputs.

v2 PREFERS the cached titled-player crosswalk (8,566+ canonical handles already
hold the right answer for almost every elite GM) and, when it must fall through
to a live lookup, VALIDATES that the account has elite-credible signals before
accepting it. A non-credible match is rejected — the caller uses an uninformed
prior and the AI can refine via its own research, which is strictly better than
pricing off a stub account.

Order of preference (highest confidence first):
  1. Exact cached match on display_name → canonical titled handle.
  2. Curated known-handle map (``known_handles.KNOWN_TT_HANDLES``) — the
     recurring elite TT pool resolves here BEFORE any fuzzy / substring
     matching, so a junk provisional account can never outrank the verified
     canonical handle.
  3. Fuzzy cached match (collapsed/surname) against TITLED players only.
  4. Live titled-directory search (GM/IM/FM/WGM/WIM/WFM) for a surname match.
  5. Direct lookup (Lichess then Chess.com) BUT validated for elite-credible
     signals.
  6. None (do NOT return a low-credibility match) + a negative-cache entry so
     dead lookups aren't re-hammered every cycle.
"""

from __future__ import annotations

import logging
import time
import unicodedata

from config import cfg_get
from niches.chess.features import candidate_usernames
from niches.chess.known_handles import known_handle

log = logging.getLogger(__name__)

# Elite-credibility thresholds (see ``_is_elite_credible``).
_MIN_ELITE_RATING = 1800
_MIN_TOTAL_GAMES = 20
# Titles swept by the live titled-directory search (step 3).
_TITLED_DIRECTORY = ("GM", "IM", "FM", "WGM", "WIM", "WFM")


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
        # Consulted when generating direct-lookup candidates: a known elite
        # player resolves to their verified handle without guessing usernames.
        self.roster = dict(roster or {})
        # Days to wait before retrying a name that previously failed to resolve.
        self.negative_ttl_days = cfg_get(config,
                                         "player_resolver_negative_ttl_days", 7)

    # ------------------------------------------------------------------ API
    def resolve(self, display_name: str) -> dict | None:
        """Resolve a display name to a verified handle + ratings, or None.

        Returns ``{handle, platform, blitz_rating, rapid_rating,
        classical_rating, source, confidence}`` where ``source`` is one of
        ``cache_canonical`` | ``cache_fuzzy`` | ``titled_directory`` |
        ``chesscom_validated``. None means "no credible handle" — the caller
        should use an uninformed prior rather than a wrong answer.
        """
        if not display_name or not display_name.strip():
            return None
        name = display_name.strip()

        # 1. Exact cached match (canonical titled handle or a persisted alias).
        cached = self._cache_lookup(name)
        if cached is not None:
            kind, payload = cached
            if kind == "hit":
                return {**payload, "source": "cache_canonical", "confidence": 1.0}
            if kind == "negative":
                return None
            # kind == "stale" → fall through and re-resolve.

        prior_fail = 0
        if self.memory is not None:
            row = self.memory.get_player_handle(name)
            if row is not None:
                prior_fail = int(row.get("fail_count", 0) or 0)

        normalized = self._normalize_display_name(name)

        # 2. Fuzzy cache match — only against titled players (is_titled OR
        #    rating ≥ 2200), never a random low-rated handle, so a junk account
        #    can never win here.
        if self.memory is not None:
            fuzzy = self.memory.find_titled_handle_by_fuzzy_name(normalized)
            if fuzzy:
                self._persist_alias(name, fuzzy)
                return {**fuzzy, "source": "cache_fuzzy", "confidence": 0.85}

        # 3. Curated known-handle map. Sits AHEAD of every LIVE lookup (the only
        #    junk-prone steps): the recurring elite TT pool resolves to its
        #    verified canonical handle here, so a junk surname-matching stub
        #    account can never be guessed for them. This is the robust fix for
        #    "Sevian → 600-rated stub" when the titled-player crosswalk hasn't
        #    been (fully) bootstrapped yet. The elite-only cache + fuzzy steps
        #    above already return the canonical handle when it IS cached.
        curated = self._curated_lookup(name)
        if curated is not None:
            self._persist_alias(name, curated)
            return {**curated, "source": "known_handle", "confidence": 0.95}

        # 4. Live titled-directory search (rate-limited; only when a titled
        #    directory is available).
        titled_hit = self._search_titled_directory(normalized)
        if titled_hit:
            self._persist_alias(name, titled_hit)
            return {**titled_hit, "source": "titled_directory", "confidence": 0.80}

        # 5. Last resort: direct lookup, but REJECT non-credible accounts.
        direct = self._direct_lookup(name)
        if direct is not None and self._is_elite_credible(direct):
            self._persist_alias(name, direct)
            return {**direct, "source": "chesscom_validated", "confidence": 0.65}

        # 6. Better to return None than a wrong answer. The model will use an
        #    uninformed prior; the AI can refine via its own research.
        log.info(
            "chess: could not resolve %r to a credible handle (%d candidate "
            "rejected as non-credible). Caller should use uninformed prior.",
            name, 1 if direct is not None else 0)
        self._persist_negative(name, prior_fail + 1)
        return None

    def blitz_rating(self, display_name: str) -> int | None:
        """Convenience: the blitz rating for a resolved player, or None."""
        res = self.resolve(display_name)
        return res.get("blitz_rating") if res else None

    # ----------------------------------------------------- curated handles
    def _curated_lookup(self, name: str) -> dict | None:
        """Resolve via the curated ``KNOWN_TT_HANDLES`` map, then attach ratings
        from (in order) the cached crosswalk row for that handle, or a live
        credible lookup. Returns the canonical handle even when no ratings can
        be fetched — the caller/model then abstains on a missing rating, which is
        strictly better than pricing off a wrong account."""
        handle = known_handle(name)
        if not handle:
            return None
        return self._resolution_for_handle(handle)

    def _resolution_for_handle(self, handle: str) -> dict:
        """Build a resolution for a KNOWN-GOOD canonical handle: prefer the
        cached crosswalk row's ratings, else a live Chess.com lookup of exactly
        this handle. The curated handle is trusted, so this never rejects it —
        worst case it returns the handle with unknown ratings."""
        if self.memory is not None:
            row = self.memory.get_player_handle(handle)
            if row is not None and row.get("handle"):
                res = self._resolution_from_row(row)
                res["canonical_handle"] = handle
                return res
        cred = self._lookup_handle_credible(handle)
        if cred is not None:
            cred["canonical_handle"] = handle
            return cred
        return {"handle": handle, "platform": "chesscom", "blitz_rating": None,
                "rapid_rating": None, "classical_rating": None,
                "canonical_handle": handle}

    # ----------------------------------------------------------- normalize
    @staticmethod
    def _normalize_display_name(name: str) -> str:
        """Lowercase and strip diacritics ('Réti' → 'reti'). The canonical key
        the cache/directory searches match against."""
        nfkd = unicodedata.normalize("NFKD", name)
        stripped = "".join(c for c in nfkd if not unicodedata.combining(c))
        return stripped.lower().strip()

    # ----------------------------------------------------- credibility gate
    def _is_elite_credible(self, candidate: dict) -> bool:
        """Reject accounts that lack signals consistent with a player Kalshi
        would create a market for. Real elite players have rating history and
        game volume; a 1-game provisional stub has neither.

        Reject when: no rating at all; the best rating is below 1800 (very
        generous — even a mostly-inactive titled player clears this); fewer than
        20 games on file when the count is known; or every rating is
        provisional."""
        ratings = [candidate.get("blitz_rating"),
                   candidate.get("rapid_rating"),
                   candidate.get("classical_rating")]
        real_ratings = [r for r in ratings if r is not None]
        if not real_ratings:
            return False
        if max(real_ratings) < _MIN_ELITE_RATING:
            return False
        total_games = candidate.get("total_games")
        if total_games is not None and total_games < _MIN_TOTAL_GAMES:
            return False
        if candidate.get("all_provisional", False):
            return False
        return True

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
        """Username variants to try for a direct lookup, best first: the curated
        roster handle for a known player, then lastname / collapsed full name
        (from features.candidate_usernames) plus lowercased no-space forms."""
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

    @staticmethod
    def _candidate_from_records(handle: str, platform: str,
                                records: list[dict]) -> dict | None:
        """Build a credibility-annotated candidate from a source's player
        records, or None if no rating was returned (the source doesn't know
        this username)."""
        ratings = _ratings_by_tc(records)
        if not ratings:
            return None
        games_vals = [r.get("games") for r in records
                      if r.get("rating") is not None]
        known = [int(g) for g in games_vals if g is not None]
        total_games = sum(known) if known else None
        provs = [bool(r.get("prov")) for r in records
                 if r.get("rating") is not None]
        all_prov = bool(provs) and all(provs)
        return {
            "handle": handle,
            "platform": platform,
            "blitz_rating": ratings.get("blitz"),
            "rapid_rating": ratings.get("rapid"),
            "classical_rating": ratings.get("classical"),
            "total_games": total_games,
            "all_provisional": all_prov,
        }

    def _search_titled_directory(self, normalized: str) -> dict | None:
        """Step 3: scan the live Chess.com titled-player directory for a handle
        that matches the collapsed full name (strongest), else a surname
        substring, then validate the match's credibility. No-op when no titled
        directory source is wired (the cache covers the common case)."""
        if self.chesscom is None or not hasattr(self.chesscom,
                                                 "get_titled_players"):
            return None
        collapsed = normalized.replace(" ", "").replace(".", "")
        tokens = [t for t in normalized.replace(".", " ").split() if len(t) > 1]
        surname = tokens[-1] if tokens else collapsed
        match = None
        for title in _TITLED_DIRECTORY:
            try:
                handles = self.chesscom.get_titled_players(title)
            except Exception as exc:  # noqa: BLE001 — a dead list ≠ a crash
                log.info("resolver: titled list %s fetch failed: %s", title, exc)
                continue
            for h in handles:
                if h and h.lower() == collapsed:
                    match = h
                    break
            if match:
                break
            if len(surname) >= 4:
                for h in handles:
                    if h and surname in h.lower():
                        match = h
                        break
            if match:
                break
        if not match:
            return None
        return self._lookup_handle_credible(match)

    def _lookup_handle_credible(self, handle: str) -> dict | None:
        """Fetch one handle's Chess.com stats and return a candidate only when
        it passes the elite-credibility gate."""
        if self.chesscom is None:
            return None
        try:
            records = self.chesscom.get({"kind": "player", "username": handle})
        except Exception as exc:  # noqa: BLE001
            log.info("resolver: handle %r stats fetch failed: %s", handle, exc)
            return None
        cand = self._candidate_from_records(handle, "chesscom", records)
        if cand is not None and self._is_elite_credible(cand):
            return cand
        return None

    def _direct_lookup(self, name: str) -> dict | None:
        """Step 4: try Lichess then Chess.com for each username variant. Returns
        the first ELITE-CREDIBLE candidate; failing that, the first
        non-credible candidate found (so the caller can log the rejection and
        fall back to an uninformed prior)."""
        fallback: dict | None = None
        for source, platform in ((self.lichess, "lichess"),
                                 (self.chesscom, "chesscom")):
            if source is None:
                continue
            for username in self._candidates(name):
                try:
                    records = source.get({"kind": "player",
                                          "username": username})
                except Exception as exc:  # noqa: BLE001 — a dead lookup ≠ a crash
                    log.info("resolver: %s lookup of %r failed: %s",
                             platform, username, exc)
                    continue
                cand = self._candidate_from_records(username, platform, records)
                if cand is None:
                    continue
                if self._is_elite_credible(cand):
                    return cand
                if fallback is None:
                    fallback = cand
        return fallback

    def _persist_alias(self, name: str, resolution: dict) -> None:
        if self.memory is None:
            return
        try:
            self.memory.upsert_player_handle_alias(
                name, handle=resolution.get("handle"),
                platform=resolution.get("platform"),
                blitz_rating=resolution.get("blitz_rating"),
                rapid_rating=resolution.get("rapid_rating"),
                classical_rating=resolution.get("classical_rating"),
                canonical_handle=(resolution.get("canonical_handle")
                                  or resolution.get("handle")))
        except Exception:  # noqa: BLE001 — caching is best-effort
            log.exception("resolver: persist alias failed for %r", name)

    def _persist_negative(self, name: str, fail_count: int) -> None:
        if self.memory is None:
            return
        try:
            self.memory.upsert_player_handle_negative_cache(
                name, fail_count=fail_count)
        except Exception:  # noqa: BLE001
            log.exception("resolver: persist negative failed for %r", name)
