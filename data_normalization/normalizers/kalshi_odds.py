"""Normalizer for the Kalshi odds source.

Maps a Kalshi market record into a canonical ``MarketOdds``.
"""

from __future__ import annotations

from data_normalization.canonical_shapes import CanonicalMeta, MarketOdds


class KalshiOddsNormalizer:
    """Wraps ``KalshiOddsSource`` and returns canonical ``MarketOdds``."""

    source_name = "kalshi_odds"

    def __init__(self, source) -> None:
        self.source = source

    def get_market_odds(self, market_id: str,
                        series: str | None = None) -> MarketOdds:
        """Canonical YES/NO quotes for one market id. ``entity_not_found`` when
        the id isn't present in the open-markets listing."""
        q = {"market_id": market_id, "series": series}
        if self.source is None:
            return MarketOdds.empty(self.source_name, "disabled",
                                    "kalshi_odds source not registered", q,
                                    market_id=market_id)
        try:
            markets = self.source.get_markets(series or "")
        except Exception as exc:  # noqa: BLE001
            return MarketOdds.empty(self.source_name, "source_unavailable",
                                    str(exc)[:200], q, market_id=market_id)
        match = next((m for m in (markets or [])
                      if getattr(m, "market_id", None) == market_id), None)
        if match is None:
            return MarketOdds.empty(self.source_name, "entity_not_found",
                                    f"{market_id} not in open markets", q,
                                    market_id=market_id)
        return MarketOdds(
            market_id=market_id,
            yes_bid=getattr(match, "yes_bid", None),
            yes_ask=getattr(match, "yes_ask", None),
            volume=getattr(match, "volume", None),
            meta=CanonicalMeta.ok(self.source_name, q),
        )
