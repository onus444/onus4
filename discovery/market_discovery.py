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

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Optional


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
