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
    # Sprint 5: esports v1 is SCOPED TO CS2 ONLY. The allowlist holds CS2 series
    # tickers; the denylist confirms the false positives from the live run plus
    # the other-game series that are out of scope until they get dedicated data
    # sources. New CS2 series graduate onto the allowlist via LLM verification.
    SERIES_ALLOWLIST = {
        "KXCS2GAME", "KXCS2MAP", "KXCS2",
    }
    SERIES_DENYLIST = {
        # Confirmed false positives from the last run:
        "KXCODINGMODEL", "KXTESLASEMI", "KXCODEAI", "KXESPORTSTEST",
        "KXEWCLEAGUEOFLEGENDS",   # featured at an event, not actual matches
        # League/Valorant/Dota/CoD/OW series — out of scope for v1:
        "KXLOLGAME", "KXVALORANT", "KXDOTA2GAME", "KXCODGAME", "KXOVERWATCH",
    }
    KEYWORD_HINTS = ["cs2", "counter-strike", "counterstrike"]

    # Title substrings that identify a CS2 market in the offline fallback scan.
    _CS2_ALIASES = ["cs2", "counter-strike", "counter strike", "counterstrike",
                    "csgo", "cs:go"]

    # "NaVi vs G2", "G2 to beat FaZe"
    _VS_RE = re.compile(
        r"(.+?)\s+(?:vs\.?|versus|to beat|beats?|defeats?)\s+(.+?)"
        r"(?:\?|$|\s+(?:at|in|—|-)\s)",
        re.IGNORECASE)

    def __init__(self, matcher=None, memory=None) -> None:
        self.matcher = matcher
        self.memory = memory
        # Instance-local copies so the running allowlist can grow without
        # leaking across instances/tests.
        self.SERIES_ALLOWLIST = set(type(self).SERIES_ALLOWLIST)
        self.SERIES_DENYLIST = set(type(self).SERIES_DENYLIST)

    @property
    def niche_name(self) -> str:
        return "esports"

    # ---------------------------------------------------- series-first API
    # ``classify_series_cheap`` is inherited from NicheDiscovery and works off
    # SERIES_ALLOWLIST / SERIES_DENYLIST / KEYWORD_HINTS declared above.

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
        """Full-catalog fallback scan (used only when series-first discovery is
        empty). CS2-only: allowlisted series are claimed, denylisted series are
        skipped, and the keyword pass only claims markets that look like CS2."""
        claimed: dict[str, DiscoveredMarket] = {}
        try:
            self._pass_series(all_markets, claimed)
            self._pass_keyword(all_markets, claimed)
        except Exception:  # noqa: BLE001 — discovery must never crash a scan
            log.exception("esports discovery: claim_markets failed")
        return list(claimed.values())

    def _series_ok(self, series: str) -> bool:
        s = (series or "").upper()
        return bool(s) and s in self.SERIES_ALLOWLIST and s not in self.SERIES_DENYLIST

    def _pass_series(self, markets, claimed) -> None:
        for m in markets:
            if self._series_ok(m.get("series_ticker", "")):
                self._claim(m, claimed)

    def _pass_keyword(self, markets, claimed) -> None:
        """Zero-LLM keyword/regex pass for the fallback scan. CS2-only: a market
        is claimed only if it references CS2 (or a known CS2 team alongside a
        CS2/LAN context) and isn't under a denylisted series."""
        for m in markets:
            ticker = m.get("ticker", "")
            if not ticker or ticker in claimed:
                continue
            if (m.get("series_ticker", "") or "").upper() in self.SERIES_DENYLIST:
                continue
            text = f"{m.get('title', '')} {m.get('subtitle', '')}".lower()
            if not any(alias in text for alias in self._CS2_ALIASES):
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

        # v1 is CS2-only: the game is always CS2 for a claimed esports market.
        game = "CS2"
        m = self._VS_RE.search(text)
        if m:
            a = _clean_team(m.group(1))
            b = _clean_team(m.group(2))
            if a and b:
                return {"match_type": "match_winner", "team_a": a, "team_b": b,
                        "game": game, "tournament": None, "matched_by": "regex"}

        return {"match_type": "other", "team_a": None, "team_b": None,
                "game": game, "tournament": None, "matched_by": "regex"}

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
