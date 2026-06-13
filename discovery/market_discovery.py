"""Discovery ABC + the DiscoveredMarket record.

A ``DiscoveredMarket`` is a Kalshi market a niche has *claimed*: it is the
hand-off object from the discovery layer to the rest of the system. It carries
the full ticker hierarchy (series → event → market) so settlement polling and
cross-market learning can navigate Kalshi's structure, plus niche-extracted
metadata (players, teams, tournament) that the niche understands.

``NicheDiscovery`` is the plugin boundary. Each niche implements it to turn the
raw Kalshi catalog into the subset of markets it can price. Implementations
must NEVER raise out of ``claim_markets`` — a niche that crashes during
discovery would take down every other niche's discovery in the same pass.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Optional

from config import cfg_get

log = logging.getLogger(__name__)


@dataclass
class DiscoveredMarket:
    """A Kalshi market that a niche has claimed and wants to predict."""

    market_id: str          # Kalshi ticker (e.g. KXCHESSTT-25JUN17-CARLSEN)
    event_ticker: str       # Parent event (e.g. KXCHESSTT-25JUN17)
    series_ticker: str      # Grandparent series (e.g. KXCHESSTT)
    title: str              # Human-readable market title
    niche: str              # Which niche claimed this
    closes_at: str = ""     # ISO timestamp (Kalshi close_time, as given)
    yes_bid: Optional[float] = None     # [0,1] dollars
    yes_ask: Optional[float] = None     # [0,1] dollars
    volume: int = 0
    category: str = ""      # Kalshi category string
    metadata: dict = field(default_factory=dict)  # niche-specific extras
    # e.g. chess: {"player_a": "Carlsen", "player_b": "Firouzja",
    #              "tournament": "Titled Tuesday", "market_type": "match_winner"}
    # e.g. esports: {"team_a": "NaVi", "team_b": "G2", "game": "CS2",
    #                "tournament": "IEM"}

    @property
    def mid(self) -> Optional[float]:
        if self.yes_bid is None or self.yes_ask is None:
            return None
        return (self.yes_bid + self.yes_ask) / 2.0


class NicheDiscovery(ABC):
    """ABC for per-niche Kalshi market discovery.

    Each niche implements this to claim markets from the catalog. Single
    responsibility: given a list of raw Kalshi market dicts, return the ones
    this niche can predict, with metadata extracted.
    """

    @property
    @abstractmethod
    def niche_name(self) -> str:
        ...

    @abstractmethod
    def claim_markets(self, all_markets: list[dict]) -> list[DiscoveredMarket]:
        """Given the full Kalshi market catalog, return markets this niche
        claims.

        The niche uses series tickers, category strings, title patterns, and
        (as a safety net) LLM fuzzy matching to identify its markets. Returns
        ``DiscoveredMarket`` objects with extracted metadata. Never raises —
        log and skip on errors.
        """
        ...

    @abstractmethod
    def extract_metadata(self, market: dict) -> Optional[dict]:
        """Extract niche-specific metadata from a raw Kalshi market dict.

        Returns ``None`` if this market cannot be parsed (skip it).
        Chess: player names, tournament name, market type.
        Esports: team names, game title, tournament.
        """
        ...

    # ----------------------------------------------------- series-first API
    # These power the cost-fixing series-first flow (DiscoveryCoordinator).
    # Concrete defaults are provided so a minimal niche still works; the
    # bundled niches override both with sharper heuristics.
    def classify_series_cheap(self, series: dict) -> tuple[Optional[str], str, str]:
        """Cheap, zero-LLM series classification.

        Returns ``(classification, method, reasoning)``. ``classification`` is
        ``"match"`` when a heuristic is confident, otherwise ``None`` (the
        series is ambiguous and goes to the LLM batch). Never returns
        ``"no_match"`` cheaply — only the LLM rules a series out, so an
        unfamiliar-but-relevant series isn't silently dropped. Default: all
        series ambiguous."""
        return (None, "", "")

    def claim_series_markets(self, markets: list[dict]) -> list[DiscoveredMarket]:
        """Turn the markets of an already-matched series into
        ``DiscoveredMarket`` objects (regex metadata, no LLM). Default: claim
        every market via ``extract_metadata`` and never raise."""
        out: list[DiscoveredMarket] = []
        seen: set[str] = set()
        for m in markets:
            ticker = m.get("ticker", "")
            if not ticker or ticker in seen:
                continue
            seen.add(ticker)
            try:
                meta = self.extract_metadata(m) or {"matched_by": "series"}
                meta.setdefault("matched_by", "series")
                out.append(DiscoveredMarket(
                    market_id=ticker,
                    event_ticker=m.get("event_ticker", ""),
                    series_ticker=m.get("series_ticker", ""),
                    title=m.get("title", ""),
                    niche=self.niche_name,
                    closes_at=str(m.get("close_time", "") or ""),
                    yes_bid=m.get("yes_bid"),
                    yes_ask=m.get("yes_ask"),
                    volume=int(m.get("volume", 0) or 0),
                    category=m.get("category", ""),
                    metadata=meta,
                ))
            except Exception:  # noqa: BLE001 — one bad market ≠ stop the series
                log.exception("claim_series_markets failed on %r", ticker)
        return out


@dataclass
class SeriesMatch:
    """A series a niche has claimed, with how it was classified — the raw
    material for the ``discovery_complete`` embed."""

    series_ticker: str
    title: str
    category: str
    method: str                 # memory | category | keyword | llm
    confidence: Optional[float]
    reasoning: str
    markets: list = field(default_factory=list)  # list[DiscoveredMarket]

    @property
    def volume(self) -> int:
        return sum(int(getattr(m, "volume", 0) or 0) for m in self.markets)


@dataclass
class DiscoveryResult:
    """One niche's discovery outcome for a run."""

    niche: str
    markets: list = field(default_factory=list)         # list[DiscoveredMarket]
    series_matched: list = field(default_factory=list)  # list[SeriesMatch]
    newly_classified: int = 0                           # series classified by LLM this run


class DiscoveryCoordinator:
    """Owns the *discovery decision*: which series belong to each niche and
    which markets to claim — kept out of the orchestrator (wiring-only).

    Series-first and cheapest-first:
      1. Memory lookup — already-classified series skip everything.
      2. Cheap passes — ticker prefix / category / title keyword → match.
      3. LLM batch — only the ambiguous remainder, ONE call per niche, via
         tool_use (guaranteed structured output).
      4. Cache every verdict (match AND no_match) in memory, permanently.
      5. For matched series, fetch open markets and extract metadata (regex).

    Steady state: every series is cached, so a run makes ZERO LLM calls.
    """

    def __init__(self, catalog, discoveries: dict, memory, matcher=None,
                 reporter=None, config=None, budget=None) -> None:
        self.catalog = catalog
        self.discoveries = discoveries
        self.memory = memory
        self.matcher = matcher
        self.reporter = reporter
        self.config = config
        self.budget = budget

    def discover(self) -> dict[str, "DiscoveryResult"]:
        """Run discovery for every niche. Returns ``{niche: DiscoveryResult}``.

        The per-cycle budget counter is reset by the scan loop (which owns the
        cycle), not here — discovery is only one consumer of the LLM budget."""
        results: dict[str, DiscoveryResult] = {}
        for niche_name, disc in self.discoveries.items():
            try:
                results[niche_name] = self._discover_niche(niche_name, disc)
            except Exception:  # noqa: BLE001 — one niche must not stop the rest
                log.exception("discovery(%s): coordinator pass failed",
                              niche_name)
                results[niche_name] = DiscoveryResult(niche=niche_name)
        return results

    # ------------------------------------------------------------------
    def _discover_niche(self, niche_name: str, disc) -> "DiscoveryResult":
        try:
            series = self.catalog.get_all_series()
        except Exception:  # noqa: BLE001 — a dead catalog must not stop scanning
            log.exception("discovery(%s): series catalog fetch failed",
                          niche_name)
            series = []

        matched: list[SeriesMatch] = []
        ambiguous: list[dict] = []
        threshold = cfg_get(self.config, "llm_match_confidence_threshold", 0.85)

        for s in series:
            ticker = (s.get("series_ticker") or "").strip()
            if not ticker:
                continue
            cached = self.memory.get_series_classification(ticker, niche_name)
            if cached is not None:
                if cached.get("classification") == "match":
                    matched.append(SeriesMatch(
                        series_ticker=ticker, title=s.get("title", ""),
                        category=s.get("category", ""),
                        method="memory",
                        confidence=cached.get("confidence"),
                        reasoning=cached.get("reasoning", "")))
                continue
            cls, method, reasoning = disc.classify_series_cheap(s)
            if cls == "match":
                self.memory.set_series_classification(
                    ticker, niche_name, "match", 1.0, method, reasoning,
                    s.get("title", ""), s.get("category", ""))
                matched.append(SeriesMatch(
                    series_ticker=ticker, title=s.get("title", ""),
                    category=s.get("category", ""), method=method,
                    confidence=1.0, reasoning=reasoning))
            else:
                ambiguous.append(s)

        newly = self._classify_ambiguous(niche_name, ambiguous, matched,
                                         threshold)

        # Fetch markets for every matched series (the only catalog enumeration).
        all_markets: list = []
        for sm in matched:
            try:
                raw = self.catalog.get_series_markets(sm.series_ticker)
            except Exception:  # noqa: BLE001
                log.exception("discovery(%s): market fetch failed for series %s",
                              niche_name, sm.series_ticker)
                raw = []
            sm.markets = disc.claim_series_markets(raw)
            all_markets.extend(sm.markets)

        self._persist_and_report(niche_name, all_markets, matched, newly)
        log.info("discovery(%s): %d series matched, %d markets claimed "
                 "(%d series newly classified by LLM)", niche_name,
                 len(matched), len(all_markets), newly)
        return DiscoveryResult(niche=niche_name, markets=all_markets,
                               series_matched=matched, newly_classified=newly)

    def _classify_ambiguous(self, niche_name: str, ambiguous: list[dict],
                            matched: list[SeriesMatch], threshold: float) -> int:
        """One LLM batch over the ambiguous series; cache every verdict."""
        if not ambiguous or self.matcher is None or not self.matcher.enabled:
            return 0
        compact = [{"series_ticker": s.get("series_ticker"),
                    "title": s.get("title", ""),
                    "category": s.get("category", "")} for s in ambiguous]
        by_ticker = {s.get("series_ticker"): s for s in ambiguous}
        newly = 0
        for r in self.matcher.classify_series(niche_name, compact,
                                              budget=self.budget):
            tk = r.get("series_ticker")
            s = by_ticker.get(tk)
            if s is None:
                continue
            conf = float(r.get("confidence", 0.0) or 0.0)
            is_match = bool(r.get("is_match")) and conf >= threshold
            cls = "match" if is_match else "no_match"
            self.memory.set_series_classification(
                tk, niche_name, cls, conf, "llm", r.get("reasoning", ""),
                s.get("title", ""), s.get("category", ""))
            newly += 1
            if is_match:
                matched.append(SeriesMatch(
                    series_ticker=tk, title=s.get("title", ""),
                    category=s.get("category", ""), method="llm",
                    confidence=conf, reasoning=r.get("reasoning", "")))
        return newly

    def _persist_and_report(self, niche_name: str, markets: list,
                            matched: list[SeriesMatch], newly: int) -> None:
        for m in markets:
            is_new = not self.memory.is_known(m.market_id)
            self.memory.upsert_market(m)
            if is_new and self.reporter is not None:
                self.reporter.new_market_found(niche_name, m)
        if self.reporter is not None:
            self.reporter.discovery_complete(niche_name, markets,
                                             series_matched=matched,
                                             newly_classified=newly)
