"""LLM-powered fuzzy market matcher.

Adapted from the SOY BOYS ``llm_matcher``. Single responsibility: given a list
of Kalshi market titles/tickers and a niche description, use the LLM in ONE
batch call to identify which markets belong to the niche and extract structured
metadata.

Design decisions (inherited from SOY BOYS, kept deliberately):
  * One prompt per niche per discovery run — NOT one prompt per market. The
    model sees the full picture at once; this is the cheap path.
  * Confidence threshold: only matches >= ``llm_match_confidence_threshold``
    (default 0.85) are returned.
  * Results are meant to be cached by the caller in ``MarketMemory`` — a market
    matched once should never be re-sent. The matcher itself is stateless; the
    discovery layer filters already-known tickers before calling.
  * If the LLM is unavailable (no ``ai_enabled`` / no API key / API error),
    ``match`` returns ``[]`` silently. Discovery falls back to keyword/regex
    matching, so the system keeps discovering without the LLM.

The matcher returns plain dicts (one per claimed market) keyed by ``ticker``
with niche-specific fields plus ``confidence``. The niche turns these into
``DiscoveredMarket`` objects — the matcher stays niche-agnostic.
"""

from __future__ import annotations

import json
import logging
from typing import Optional

from config import cfg_get

log = logging.getLogger(__name__)


CHESS_SYSTEM_PROMPT = """You are an expert at identifying chess prediction markets.
You will receive a list of Kalshi market titles and tickers. Identify which ones are
chess markets and extract structured data from each.

For each chess market return:
- ticker: the Kalshi ticker (copy it exactly)
- market_type: "match_winner" | "tournament_winner" | "rating_change" | "other"
- player_a: first player name (for match markets) or null
- player_b: second player name (for match markets) or null
- tournament: tournament name (e.g. "Titled Tuesday", "FIDE World Championship") or null
- confidence: 0.0-1.0

Only return markets you are confident are chess-related (confidence >= 0.85).
Respond ONLY with a JSON object {"markets": [...]}. No markdown, no backticks."""

ESPORTS_SYSTEM_PROMPT = """You are an expert at identifying esports prediction markets.
You will receive a list of Kalshi market titles and tickers. Identify which ones are
esports markets and extract structured data from each.

For each esports market return:
- ticker: the Kalshi ticker (copy it exactly)
- match_type: "match_winner" | "tournament_winner" | "map_winner" | "other"
- team_a: first team name (for match markets) or null
- team_b: second team name (for match markets) or null
- game_title: the game ("CS2", "League of Legends", "Valorant", "Call of Duty",
  "Overwatch", "Dota 2") or null
- tournament: tournament name (e.g. "IEM Cologne", "Worlds") or null
- confidence: 0.0-1.0

Only return markets you are confident are esports-related (confidence >= 0.85).
Respond ONLY with a JSON object {"markets": [...]}. No markdown, no backticks."""


class NicheMarketMatcher:
    """One-batch LLM matcher shared across niches."""

    def __init__(self, config) -> None:
        self.config = config
        self._client = None

    # Lazy import/init so the system runs without the anthropic package or an
    # API key when ai_enabled is false (mirrors AIOrchestrator).
    def _get_client(self):
        if self._client is None:
            import anthropic
            self._client = anthropic.Anthropic()
        return self._client

    @property
    def enabled(self) -> bool:
        return bool(cfg_get(self.config, "ai_enabled", False))

    def match(self, niche_name: str, system_prompt: str,
              markets: list[dict]) -> list[dict]:
        """Identify which ``markets`` belong to ``niche_name``.

        ``markets`` is a list of ``{"ticker": str, "title": str}`` (compact —
        we never send prices or volume to the model). Returns a list of parsed
        dicts (one per claimed market) each containing at least ``ticker`` and
        ``confidence``, filtered to ``confidence >= threshold``. Returns ``[]``
        on any failure or when the LLM is disabled.
        """
        if not markets:
            return []
        if not self.enabled:
            log.debug("matcher(%s): LLM disabled — keyword fallback only",
                      niche_name)
            return []

        threshold = cfg_get(self.config, "llm_match_confidence_threshold", 0.85)
        batch_size = cfg_get(self.config, "llm_match_max_markets_per_batch", 100)

        claimed: list[dict] = []
        try:
            for start in range(0, len(markets), batch_size):
                batch = markets[start:start + batch_size]
                claimed.extend(self._match_batch(niche_name, system_prompt,
                                                 batch))
        except Exception as exc:  # noqa: BLE001 — degrade to keyword matching
            log.warning("matcher(%s): LLM match failed, falling back to "
                        "keyword matching: %s", niche_name, exc)
            return []

        valid = [c for c in claimed
                 if c.get("ticker") and float(c.get("confidence", 0.0)) >= threshold]
        log.info("matcher(%s): %d/%d markets claimed at confidence >= %.2f",
                 niche_name, len(valid), len(markets), threshold)
        return valid

    # ------------------------------------------------------------------
    def _match_batch(self, niche_name: str, system_prompt: str,
                     batch: list[dict]) -> list[dict]:
        client = self._get_client()
        model = cfg_get(self.config, "ai_model", "claude-opus-4-8")
        max_tokens = cfg_get(self.config, "ai_max_tokens", 2000)

        # Compact, one line per market — the cheap-token format from SOY BOYS.
        lines = "\n".join(
            f"{m.get('ticker', '')} | {m.get('title', '')}" for m in batch)
        user = (f"Identify the {niche_name} markets in this list and extract "
                f"their structured data:\n\n{lines}")

        response = client.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=system_prompt,
            messages=[{"role": "user", "content": user}],
        )
        text = "".join(b.text for b in response.content
                       if getattr(b, "type", "") == "text")
        return self._parse(text)

    @staticmethod
    def _parse(text: str) -> list[dict]:
        """Validate the LLM's JSON. Tolerates either a bare list or the
        documented ``{"markets": [...]}`` envelope, and strips stray
        markdown fences if the model added them anyway."""
        if not text:
            return []
        cleaned = text.strip()
        if cleaned.startswith("```"):
            cleaned = cleaned.strip("`")
            # Drop a leading "json" language hint if present.
            if cleaned.lstrip().lower().startswith("json"):
                cleaned = cleaned.lstrip()[4:]
        try:
            data = json.loads(cleaned)
        except (json.JSONDecodeError, ValueError):
            log.warning("matcher: could not parse LLM JSON: %.200r", text)
            return []
        if isinstance(data, dict):
            data = data.get("markets", [])
        if not isinstance(data, list):
            return []
        return [d for d in data if isinstance(d, dict)]


def system_prompt_for(niche_name: str) -> Optional[str]:
    """The built-in system prompt for a niche, or None if none is bundled."""
    return {"chess": CHESS_SYSTEM_PROMPT,
            "esports": ESPORTS_SYSTEM_PROMPT}.get(niche_name)
