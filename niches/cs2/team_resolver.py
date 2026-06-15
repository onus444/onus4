"""CS2 team resolver — display name / shortcode → canonical team entry.

Pattern parallel to ``niches/chess/player_resolver.py`` (same root-cause class:
entity resolution; different domain). Exact-string matching against the match
feed was discarding real CS2 data when teams were listed under aliases (TDK =
"tropa do kingui", Coalesce = "ex-coalesce", roster reshuffles/rebrands). The
quant then said "insufficient match history" and used a 0.50 prior.

Resolution order (highest confidence first):
  1. Curated alias map (``KNOWN_TEAM_ALIASES``) — fast, exact.
  2. Exact match against the canonical names already present in the match feed.
  3. Fuzzy match against the match feed (token overlap / substring).
  4. Live PandaScore team search (best-effort; no-op without an API key).
  5. None — an uninformed prior is better than wrong data.
"""

from __future__ import annotations

import logging

from niches.cs2.known_teams import known_team_alias

log = logging.getLogger(__name__)


class CS2TeamResolver:
    def __init__(self, memory=None, pandascore=None,
                 known_teams: set[str] | None = None) -> None:
        self.memory = memory
        self.pandascore = pandascore
        # Canonical team names observed in the match feed (lowercased). Used for
        # exact + fuzzy verification without burning a network call.
        self.known_teams = {self._norm(t) for t in (known_teams or set()) if t}

    @staticmethod
    def _norm(name: str) -> str:
        return (name or "").strip().lower()

    def resolve(self, display_name: str) -> dict | None:
        """Resolve a display name to a canonical team entry, or None.

        Returns ``{canonical_name, source, confidence}`` where ``source`` is one
        of ``alias_map`` | ``feed_exact`` | ``feed_fuzzy`` | ``pandascore_fuzzy``.
        None means "no confident resolution" — the caller should abstain.
        """
        if not display_name or not display_name.strip():
            return None
        normalized = self._norm(display_name)

        # 1. Curated alias map.
        canonical = known_team_alias(normalized)
        if canonical:
            return {"canonical_name": canonical, "source": "alias_map",
                    "confidence": 1.0}

        # 2. Exact match against the feed's canonical names.
        if normalized in self.known_teams:
            return {"canonical_name": normalized, "source": "feed_exact",
                    "confidence": 0.9}

        # 3. Fuzzy match against the feed.
        fuzzy = self._fuzzy_feed_match(normalized)
        if fuzzy:
            return {"canonical_name": fuzzy, "source": "feed_fuzzy",
                    "confidence": 0.75}

        # 4. Live PandaScore search (best-effort).
        candidate = self._pandascore_search(display_name)
        if candidate:
            return {"canonical_name": self._norm(candidate),
                    "source": "pandascore_fuzzy", "confidence": 0.7}

        # 5. Better None than wrong.
        log.info("cs2 team resolver: could not resolve %r confidently",
                 display_name)
        return None

    # ----------------------------------------------------------- internals
    def _fuzzy_feed_match(self, normalized: str) -> str | None:
        """A feed team whose name shares a meaningful token with, or contains,
        the query (e.g. 'navi' → 'natus vincere' won't match here, but
        'ex-coalesce' ↔ 'coalesce' and 'team vitality' ↔ 'vitality' will)."""
        if not normalized or not self.known_teams:
            return None
        q_tokens = {t for t in normalized.replace("-", " ").split() if len(t) > 2}
        for team in self.known_teams:
            if normalized in team or team in normalized:
                return team
            t_tokens = {t for t in team.replace("-", " ").split() if len(t) > 2}
            if q_tokens & t_tokens:
                return team
        return None

    def _pandascore_search(self, display_name: str) -> str | None:
        if self.pandascore is None or not hasattr(self.pandascore,
                                                  "search_teams"):
            return None
        try:
            candidates = self.pandascore.search_teams(display_name)
        except Exception as exc:  # noqa: BLE001 — a dead lookup ≠ a crash
            log.info("cs2 team resolver: pandascore search failed for %r: %s",
                     display_name, exc)
            return None
        for c in candidates or []:
            name = c.get("name") if isinstance(c, dict) else None
            if name:
                return name
        return None
