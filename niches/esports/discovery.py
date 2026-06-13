"""Esports-specific Kalshi market discovery.

Implements ``NicheDiscovery`` for esports — series-first, same shape as chess.
Esports is the highest-activity niche on Kalshi right now (CS2/LoL/Valorant/
CoD/OW), so getting its series classification right is where the system earns
its keep. The ``DiscoveryCoordinator`` drives ``classify_series_cheap`` (known
ticker prefix → category → title keyword) and only sends the ambiguous
remainder to the LLM in one batch; ``claim_series_markets`` then extracts
team/game metadata via regex, no LLM tokens.
"""

from __future__ import annotations

import logging
import re
from typing import Optional

from discovery.market_discovery import DiscoveredMarket, NicheDiscovery

log = logging.getLogger(__name__)


class EsportsDiscovery(NicheDiscovery):
    KNOWN_ESPORTS_SERIES = [
        "KXCS2",      # Counter-Strike 2
        "KXCSGO",
        "KXLOL",      # League of Legends
        "KXVAL",      # Valorant
        "KXVALORANT",
        "KXCOD",      # Call of Duty
        "KXOW",       # Overwatch
        "KXDOTA",     # Dota 2
        "KXESPORTS",
    ]

    ESPORTS_CATEGORIES = ["esports", "gaming"]

    # Canonical game titles + the title substrings that map to each.
    _GAME_ALIASES = {
        "CS2": ["cs2", "counter-strike", "counter strike", "csgo", "cs:go"],
        "League of Legends": ["league of legends", "lol ", " lol", "worlds",
                              "lck", "lpl", "lec"],
        "Valorant": ["valorant", "vct"],
        "Call of Duty": ["call of duty", "cod ", "cdl"],
        "Overwatch": ["overwatch", "owl"],
        "Dota 2": ["dota", "the international"],
    }

    _ADJACENT_TERMS = [
        "esports", "iem", "blast", "esl", "major", "tournament", "lan",
    ]
    # Series-title keywords for the cheap series classification pass.
    SERIES_KEYWORDS = [
        "esports", "counter-strike", "counter strike", "cs2", "csgo",
        "league of legends", "valorant", "call of duty", "overwatch", "dota",
        "iem", "blast", "esl", "vct", "lck", "lpl", "worlds",
    ]
    _KNOWN_TEAMS = [
        "navi", "natus vincere", "vitality", "faze", "spirit", "mouz", "g2",
        "heroic", "liquid", "cloud9", "fnatic", "t1", "geng", "sentinels",
        "loud", "astralis", "nip",
    ]

    # "NaVi vs G2", "G2 to beat FaZe"
    _VS_RE = re.compile(
        r"(.+?)\s+(?:vs\.?|versus|to beat|beats?|defeats?)\s+(.+?)"
        r"(?:\?|$|\s+(?:at|in|—|-)\s)",
        re.IGNORECASE)

    def __init__(self, matcher=None, memory=None) -> None:
        self.matcher = matcher
        self.memory = memory

    @property
    def niche_name(self) -> str:
        return "esports"

    # ---------------------------------------------------- series-first API
    def classify_series_cheap(self, series: dict) -> tuple[Optional[str], str, str]:
        """Cheap (zero-LLM) series classification: known ticker prefix →
        category → title keyword. Returns ``("match", method, reasoning)`` or
        ``(None, "", "")`` when ambiguous (the LLM decides)."""
        ticker = (series.get("series_ticker") or "").upper()
        title = (series.get("title") or "").lower()
        cat = (series.get("category") or "").lower()
        if ticker and any(ticker.startswith(s)
                          for s in self.KNOWN_ESPORTS_SERIES):
            return ("match", "keyword",
                    f"ticker {ticker} matches a known esports series prefix")
        if cat in self.ESPORTS_CATEGORIES:
            return ("match", "category", f"series category {cat!r} is esports")
        if any(k in title for k in self.SERIES_KEYWORDS):
            return ("match", "keyword",
                    "series title contains an esports keyword")
        return (None, "", "")

    def claim_series_markets(self, markets: list[dict]) -> list[DiscoveredMarket]:
        """Turn the markets of an already-matched esports series into
        ``DiscoveredMarket`` objects, regex metadata only."""
        claimed: dict[str, DiscoveredMarket] = {}
        for m in markets:
            try:
                meta = self.extract_metadata(m) or {"matched_by": "series"}
                meta.setdefault("matched_by", "series")
                self._claim(m, claimed, metadata=meta)
            except Exception:  # noqa: BLE001
                log.exception("esports discovery: claim_series_markets failed "
                              "on %r", m.get("ticker"))
        return list(claimed.values())

    # ------------------------------------------------------------- claim
    def claim_markets(self, all_markets: list[dict]) -> list[DiscoveredMarket]:
        claimed: dict[str, DiscoveredMarket] = {}
        try:
            self._pass_series(all_markets, claimed)
            self._pass_category(all_markets, claimed)
            self._pass_keyword(all_markets, claimed)
        except Exception:  # noqa: BLE001 — discovery must never crash a scan
            log.exception("esports discovery: claim_markets failed")
        return list(claimed.values())

    def _pass_series(self, markets, claimed) -> None:
        for m in markets:
            series = (m.get("series_ticker", "") or "").upper()
            if series and any(series.startswith(s)
                              for s in self.KNOWN_ESPORTS_SERIES):
                self._claim(m, claimed)

    def _pass_category(self, markets, claimed) -> None:
        for m in markets:
            if m.get("ticker") in claimed:
                continue
            if (m.get("category", "") or "").lower() in self.ESPORTS_CATEGORIES:
                self._claim(m, claimed)

    def _pass_keyword(self, markets, claimed) -> None:
        """Zero-LLM keyword/regex pass for the full-catalog fallback scan."""
        for m in markets:
            ticker = m.get("ticker", "")
            if not ticker or ticker in claimed:
                continue
            text = f"{m.get('title', '')} {m.get('subtitle', '')}".lower()
            game_hit = any(alias in text
                           for aliases in self._GAME_ALIASES.values()
                           for alias in aliases)
            if not (game_hit or any(t in text for t in self._ADJACENT_TERMS)
                    or any(t in text for t in self._KNOWN_TEAMS)):
                continue
            meta = self.extract_metadata(m)
            if meta is not None:
                self._claim(m, claimed, metadata=meta)

    # --------------------------------------------------------- metadata
    def extract_metadata(self, market: dict) -> Optional[dict]:
        title = market.get("title", "") or ""
        subtitle = market.get("subtitle", "") or ""
        text = f"{title} {subtitle}".strip()
        if not text:
            return None

        game = self._game_title(text)
        m = self._VS_RE.search(text)
        if m:
            a = _clean_team(m.group(1))
            b = _clean_team(m.group(2))
            if a and b:
                return {"match_type": "match_winner", "team_a": a, "team_b": b,
                        "game": game, "tournament": None, "matched_by": "regex"}

        if game:
            return {"match_type": "other", "team_a": None, "team_b": None,
                    "game": game, "tournament": None, "matched_by": "regex"}
        return None

    def _game_title(self, text: str) -> Optional[str]:
        low = text.lower()
        for game, aliases in self._GAME_ALIASES.items():
            if any(alias in low for alias in aliases):
                return game
        return None

    # ----------------------------------------------------------- helpers
    def _claim(self, m: dict, claimed: dict[str, DiscoveredMarket],
               metadata: Optional[dict] = None) -> None:
        ticker = m.get("ticker", "")
        if not ticker or ticker in claimed:
            return
        meta = metadata if metadata is not None else (self.extract_metadata(m) or {})
        claimed[ticker] = DiscoveredMarket(
            market_id=ticker,
            event_ticker=m.get("event_ticker", ""),
            series_ticker=m.get("series_ticker", ""),
            title=m.get("title", ""),
            niche="esports",
            closes_at=str(m.get("close_time", "") or ""),
            yes_bid=m.get("yes_bid"),
            yes_ask=m.get("yes_ask"),
            volume=int(m.get("volume", 0) or 0),
            category=m.get("category", ""),
            metadata=meta,
        )


_TEAM_STOPWORDS = {"the", "will", "to", "win", "wins", "match", "map", "series"}


def _clean_team(fragment: str) -> Optional[str]:
    words = [w for w in re.split(r"\s+", fragment.strip())
             if w and w.lower() not in _TEAM_STOPWORDS]
    name = " ".join(words).strip(" ?.-—")
    return name or None
