"""Normalizer for the Polymarket odds source.

Maps a Polymarket market record into a canonical ``MarketOdds``. Defensive about
the source's query shape (it is used sparsely today) — any miss becomes a
structured empty reason.
"""

from __future__ import annotations

from data_normalization.canonical_shapes import CanonicalMeta, MarketOdds


class PolymarketOddsNormalizer:
    """Wraps ``PolymarketOddsSource`` and returns canonical ``MarketOdds``."""

    source_name = "polymarket_odds"

    def __init__(self, source) -> None:
        self.source = source

    def get_market_odds(self, market_id: str) -> MarketOdds:
        q = {"market_id": market_id}
        if self.source is None:
            return MarketOdds.empty(self.source_name, "disabled",
                                    "polymarket_odds source not registered", q,
                                    market_id=market_id)
        try:
            records = self.source.get({"kind": "markets"})
        except Exception as exc:  # noqa: BLE001
            return MarketOdds.empty(self.source_name, "source_unavailable",
                                    str(exc)[:200], q, market_id=market_id)
        match = next((r for r in (records or [])
                      if r.get("market_id") == market_id), None)
        if match is None:
            return MarketOdds.empty(self.source_name, "entity_not_found",
                                    f"{market_id} not found", q,
                                    market_id=market_id)
        return MarketOdds(
            market_id=market_id,
            yes_bid=match.get("yes_bid"),
            yes_ask=match.get("yes_ask"),
            no_bid=match.get("no_bid"),
            no_ask=match.get("no_ask"),
            volume=match.get("volume"),
            meta=CanonicalMeta.ok(self.source_name, q),
        )
