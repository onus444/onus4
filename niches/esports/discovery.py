"""Esports-specific Kalshi market discovery.

Implements ``NicheDiscovery`` for esports — same three-pass structure as chess
(series → category → LLM). Esports is the highest-activity niche on Kalshi
right now (227 markets, $36M+ weekly volume across CS2/LoL/Valorant/CoD/OW), so
getting its discovery right is where the system earns its keep.

The seeded series tickers are guesses from Kalshi's naming patterns; the LLM
pass finds the real ones if the seeds are wrong.
"""

from __future__ import annotations

import logging
import re
from typing import Optional

from discovery.market_discovery import DiscoveredMarket, NicheDiscovery
from discovery.niche_market_matcher import ESPORTS_SYSTEM_PROMPT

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

    # ------------------------------------------------------------- claim
    def claim_markets(self, all_markets: list[dict]) -> list[DiscoveredMarket]:
        claimed: dict[str, DiscoveredMarket] = {}
        try:
            self._pass_series(all_markets, claimed)
            self._pass_category(all_markets, claimed)
            self._pass_llm(all_markets, claimed)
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

    def _pass_llm(self, markets, claimed) -> None:
        candidates = []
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
            if self.memory is not None and self.memory.is_known(ticker):
                continue
            candidates.append(m)

        if not candidates:
            return
        by_ticker = {m["ticker"]: m for m in candidates}

        if self.matcher is not None and self.matcher.enabled:
            compact = [{"ticker": m["ticker"], "title": m.get("title", "")}
                       for m in candidates]
            for parsed in self.matcher.match("esports", ESPORTS_SYSTEM_PROMPT,
                                             compact):
                raw = by_ticker.get(parsed.get("ticker"))
                if raw is None or raw["ticker"] in claimed:
                    continue
                meta = {
                    "match_type": parsed.get("match_type", "other"),
                    "team_a": parsed.get("team_a"),
                    "team_b": parsed.get("team_b"),
                    "game": parsed.get("game_title"),
                    "tournament": parsed.get("tournament"),
                    "matched_by": "llm",
                    "match_confidence": parsed.get("confidence"),
                }
                self._claim(raw, claimed, metadata=meta)
            return

        for m in candidates:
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
