"""Market discovery layer.

Sprint 3 addition. The discovery layer sits between the Kalshi catalog
(``data_sources/kalshi_catalog.py``) and the niches: it answers "which of the
thousands of open Kalshi markets does this niche actually want to predict?".

Single responsibility per module:
  * ``market_discovery`` — the ``DiscoveredMarket`` record and ``NicheDiscovery``
    ABC every niche implements to claim its markets.
  * ``niche_market_matcher`` — one-batch LLM fuzzy matcher, the safety net when
    series-ticker and category heuristics miss a market.

The orchestrator owns the wiring; niches own the claiming logic. Adding a new
niche means a new ``NicheDiscovery`` subclass and one line in the orchestrator's
discoveries dict — no edits to catalog, memory, or matcher infrastructure.
"""

from discovery.market_discovery import DiscoveredMarket, NicheDiscovery

__all__ = ["DiscoveredMarket", "NicheDiscovery"]
