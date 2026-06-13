"""Chess-specific Kalshi market discovery.

Implements ``NicheDiscovery`` for chess. Single responsibility: find chess
markets in the Kalshi catalog and extract player/tournament metadata.

Three-pass design, cheapest first (zero-cost heuristics before any LLM token):

  Pass 1 — series ticker match (zero API, zero LLM).
  Pass 2 — category match (zero API, zero LLM).
  Pass 3 — LLM fuzzy match over title-keyword candidates, in ONE batch. This
           is the safety net for when the seeded series tickers are wrong
           (Kalshi's real tickers may differ from the screenshot-inferred
           seeds) — the LLM finds chess markets the heuristics missed.

Markets already known to ``MarketMemory`` are excluded from the LLM batch:
a market matched once never costs LLM tokens again.
"""

from __future__ import annotations

import logging
import re
from typing import Optional

from discovery.market_discovery import DiscoveredMarket, NicheDiscovery
from discovery.niche_market_matcher import CHESS_SYSTEM_PROMPT

log = logging.getLogger(__name__)


class ChessDiscovery(NicheDiscovery):
    # Series tickers known to contain chess markets (seeded from screenshot
    # evidence; the LLM pass is the safety net if these are wrong/incomplete).
    KNOWN_CHESS_SERIES = [
        "KXCHESSTT",          # Titled Tuesday
        "KXCHESSWCC",         # World Chess Championship
        "KXCHESSWORLDCHAMPION",
        "KXCHESSGCT",         # Grand Chess Tour
        "KXCHESSOLYMPIAD",    # Chess Olympiad
        "KXFIDERATING",       # FIDE Ratings
        "KXCHESS",            # Generic chess series (prefix-matches the above)
    ]

    # Kalshi category strings that imply chess.
    CHESS_CATEGORIES = ["chess", "chess tournaments", "chess ratings"]

    # Title terms that flag a market as worth sending to the LLM in pass 3.
    _ADJACENT_TERMS = [
        "chess", "grandmaster", "fide", "checkmate", "titled tuesday",
        "candidates", "elo rating", "world champion",
    ]
    # Well-known players whose surname in a title is strong chess evidence.
    _KNOWN_PLAYERS = [
        "carlsen", "nakamura", "caruana", "nepomniachtchi", "gukesh", "pragg",
        "praggnanandhaa", "firouzja", "ding", "so", "vachier", "giri",
        "sindarov", "dommaraju", "abdusattorov", "erigaisi",
    ]

    # "Carlsen vs Firouzja", "Magnus Carlsen to beat Hikaru Nakamura?"
    _VS_RE = re.compile(
        r"(.+?)\s+(?:vs\.?|versus|to beat|beats?|defeats?)\s+(.+?)(?:\?|$|\s+in\s)",
        re.IGNORECASE)
    # "Will Magnus Carlsen win ...?"
    _WILL_WIN_RE = re.compile(r"will\s+(.+?)\s+win", re.IGNORECASE)

    _TOURNAMENT_PATTERNS = [
        (re.compile(r"titled tuesday", re.IGNORECASE), "Titled Tuesday"),
        (re.compile(r"world chess championship|world champion", re.IGNORECASE),
         "FIDE World Chess Championship"),
        (re.compile(r"grand chess tour", re.IGNORECASE), "Grand Chess Tour"),
        (re.compile(r"olympiad", re.IGNORECASE), "Chess Olympiad"),
        (re.compile(r"candidates", re.IGNORECASE), "Candidates Tournament"),
        (re.compile(r"grand swiss", re.IGNORECASE), "Grand Swiss"),
        (re.compile(r"fide", re.IGNORECASE), "FIDE"),
    ]

    def __init__(self, matcher=None, memory=None) -> None:
        self.matcher = matcher
        self.memory = memory

    @property
    def niche_name(self) -> str:
        return "chess"

    # ------------------------------------------------------------- claim
    def claim_markets(self, all_markets: list[dict]) -> list[DiscoveredMarket]:
        claimed: dict[str, DiscoveredMarket] = {}
        try:
            self._pass_series(all_markets, claimed)
            self._pass_category(all_markets, claimed)
            self._pass_llm(all_markets, claimed)
        except Exception:  # noqa: BLE001 — discovery must never crash a scan
            log.exception("chess discovery: claim_markets failed")
        return list(claimed.values())

    def _pass_series(self, markets: list[dict],
                     claimed: dict[str, DiscoveredMarket]) -> None:
        for m in markets:
            series = (m.get("series_ticker", "") or "").upper()
            if not series:
                continue
            if any(series.startswith(s) for s in self.KNOWN_CHESS_SERIES):
                self._claim(m, claimed)

    def _pass_category(self, markets: list[dict],
                       claimed: dict[str, DiscoveredMarket]) -> None:
        for m in markets:
            if m.get("ticker") in claimed:
                continue
            if (m.get("category", "") or "").lower() in self.CHESS_CATEGORIES:
                self._claim(m, claimed)

    def _pass_llm(self, markets: list[dict],
                  claimed: dict[str, DiscoveredMarket]) -> None:
        candidates = []
        for m in markets:
            ticker = m.get("ticker", "")
            if not ticker or ticker in claimed:
                continue
            text = f"{m.get('title', '')} {m.get('subtitle', '')}".lower()
            if not (any(t in text for t in self._ADJACENT_TERMS)
                    or any(p in text for p in self._KNOWN_PLAYERS)):
                continue
            # Skip markets already matched in a prior run (no repeat LLM cost).
            if self.memory is not None and self.memory.is_known(ticker):
                continue
            candidates.append(m)

        if not candidates:
            return
        by_ticker = {m["ticker"]: m for m in candidates}

        if self.matcher is not None and self.matcher.enabled:
            compact = [{"ticker": m["ticker"], "title": m.get("title", "")}
                       for m in candidates]
            for parsed in self.matcher.match("chess", CHESS_SYSTEM_PROMPT, compact):
                raw = by_ticker.get(parsed.get("ticker"))
                if raw is None or raw["ticker"] in claimed:
                    continue
                meta = {
                    "market_type": parsed.get("market_type", "other"),
                    "player_a": parsed.get("player_a"),
                    "player_b": parsed.get("player_b"),
                    "tournament": parsed.get("tournament"),
                    "matched_by": "llm",
                    "match_confidence": parsed.get("confidence"),
                }
                self._claim(raw, claimed, metadata=meta)
            return

        # Keyword fallback (LLM disabled): claim candidates we can parse with
        # regex, skip the rest rather than guess.
        for m in candidates:
            meta = self.extract_metadata(m)
            if meta is not None:
                self._claim(m, claimed, metadata=meta)

    # --------------------------------------------------------- metadata
    def extract_metadata(self, market: dict) -> Optional[dict]:
        """Regex-first extraction of players / tournament / market type.

        Batch LLM enrichment happens in pass 3 of ``claim_markets`` (one prompt
        per run, never one-per-market), so this stays cheap and offline.
        """
        title = market.get("title", "") or ""
        subtitle = market.get("subtitle", "") or ""
        text = f"{title} {subtitle}".strip()
        if not text:
            return None

        tournament = self._tournament_name(text)

        m = self._VS_RE.search(text)
        if m:
            a = _clean_name(m.group(1))
            b = _clean_name(m.group(2))
            if a and b:
                return {"market_type": "match_winner", "player_a": a,
                        "player_b": b, "tournament": tournament,
                        "matched_by": "regex"}

        m = self._WILL_WIN_RE.search(text)
        if m:
            a = _clean_name(m.group(1))
            if a:
                mtype = "tournament_winner" if tournament else "match_winner"
                return {"market_type": mtype, "player_a": a, "player_b": None,
                        "tournament": tournament, "matched_by": "regex"}

        if tournament and ("winner" in text.lower() or "win" in text.lower()):
            return {"market_type": "tournament_winner", "player_a": None,
                    "player_b": None, "tournament": tournament,
                    "matched_by": "regex"}

        if tournament:
            return {"market_type": "other", "player_a": None, "player_b": None,
                    "tournament": tournament, "matched_by": "regex"}
        return None

    def _tournament_name(self, text: str) -> Optional[str]:
        for pattern, name in self._TOURNAMENT_PATTERNS:
            if pattern.search(text):
                return name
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
            niche="chess",
            closes_at=str(m.get("close_time", "") or ""),
            yes_bid=m.get("yes_bid"),
            yes_ask=m.get("yes_ask"),
            volume=int(m.get("volume", 0) or 0),
            category=m.get("category", ""),
            metadata=meta,
        )


_STOPWORDS = {"the", "will", "to", "win", "wins", "match", "game", "round",
              "chess", "blitz", "rapid", "bullet", "a", "an"}


def _clean_name(fragment: str) -> Optional[str]:
    """Trim a title fragment down to a plausible player name."""
    words = [w for w in re.split(r"\s+", fragment.strip())
             if w and w.lower() not in _STOPWORDS]
    name = " ".join(words).strip(" ?.-")
    return name or None
