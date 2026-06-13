"""LLM series classifier — the Sprint 4 cost fix.

Single responsibility: given a list of Kalshi *series* (ticker + title +
category) and a niche, use the LLM in ONE batch call to decide which series
belong to the niche. Series → events → markets: classify a series once and
every market under it is classified for free, forever (the caller caches the
verdict in ``MarketMemory``).

Two design rules, both non-negotiable this sprint:

  * **Structured output via tool_use, never prose JSON.** The model is forced
    to call ``classify_series`` with a schema-validated argument, so it cannot
    return a "Looking through this list..." preamble that breaks the parser.
  * **One batch call per niche per run.** The ambiguous series (those the cheap
    passes couldn't classify) go up together. With memory caching the result,
    steady-state discovery makes ZERO LLM calls.

If the LLM is unavailable (no ``ai_enabled`` / no key / API error) or the
budget is exhausted, ``classify_series`` returns ``[]`` and discovery degrades
to keyword/category matching — the system keeps running without it.
"""

from __future__ import annotations

import logging
from typing import Optional

from config import cfg_get

log = logging.getLogger(__name__)


# Tool schema: the model MUST return classifications matching this shape.
CLASSIFY_SERIES_TOOL = {
    "name": "classify_series",
    "description": ("Classify a list of Kalshi prediction market series by "
                    "niche relevance. Return one entry per input series."),
    "input_schema": {
        "type": "object",
        "properties": {
            "classifications": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "series_ticker": {"type": "string"},
                        "is_match": {"type": "boolean"},
                        "confidence": {"type": "number",
                                       "minimum": 0, "maximum": 1},
                        "reasoning": {"type": "string",
                                      "description": "One sentence."},
                    },
                    "required": ["series_ticker", "is_match", "confidence",
                                 "reasoning"],
                },
            }
        },
        "required": ["classifications"],
    },
}


def _classify_system_prompt(niche_name: str) -> str:
    return (
        f"You are an expert at identifying {niche_name} prediction-market "
        f"series on Kalshi. You will receive a list of series, each with a "
        f"ticker, a title, and a category. For EVERY series, decide whether "
        f"it belongs to the {niche_name} niche and call the classify_series "
        f"tool with one classification per series. A series belongs to "
        f"{niche_name} if its markets are about {niche_name} events, players, "
        f"teams, tournaments, or ratings. Be precise: a near-miss (a different "
        f"sport, politics, economics, weather) is is_match=false. Give a "
        f"confidence in [0,1] and a one-sentence reason for each."
    )


class NicheMarketMatcher:
    """One-batch LLM series classifier shared across niches."""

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

    def classify_series(self, niche_name: str, series: list[dict],
                        budget=None) -> list[dict]:
        """Classify ``series`` (``[{series_ticker, title, category}]``) for
        ``niche_name``.

        Returns a list of ``{series_ticker, is_match, confidence, reasoning}``
        dicts. Returns ``[]`` when the LLM is disabled, the budget is spent, or
        any call fails — the caller falls back to cheap heuristics.
        """
        if not series:
            return []
        if not self.enabled:
            log.debug("classify_series(%s): LLM disabled — cheap passes only",
                      niche_name)
            return []
        if budget is not None and not budget.can_spend():
            log.warning("classify_series(%s): LLM budget exhausted — skipping "
                        "%d ambiguous series", niche_name, len(series))
            return []

        batch_size = cfg_get(self.config, "llm_match_max_markets_per_batch", 100)
        out: list[dict] = []
        try:
            for start in range(0, len(series), batch_size):
                if budget is not None and not budget.can_spend():
                    log.warning("classify_series(%s): budget hit mid-run",
                                niche_name)
                    break
                batch = series[start:start + batch_size]
                out.extend(self._classify_batch(niche_name, batch))
                if budget is not None:
                    budget.record(
                        cfg_get(self.config, "llm_est_cost_per_call_usd", 0.01))
        except Exception as exc:  # noqa: BLE001 — degrade to cheap matching
            log.warning("classify_series(%s): LLM failed, cheap passes only: %s",
                        niche_name, exc)
            return []

        log.info("classify_series(%s): classified %d/%d series via LLM",
                 niche_name, len(out), len(series))
        return out

    # ------------------------------------------------------------------
    def _classify_batch(self, niche_name: str, batch: list[dict]) -> list[dict]:
        client = self._get_client()
        model = cfg_get(self.config, "ai_model", "claude-opus-4-8")
        max_tokens = cfg_get(self.config, "ai_max_tokens", 2000)

        lines = "\n".join(
            f"{s.get('series_ticker', '')} | {s.get('title', '')} | "
            f"{s.get('category', '')}" for s in batch)
        user = (f"Classify each of these Kalshi series for the {niche_name} "
                f"niche:\n\n{lines}")

        response = client.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=_classify_system_prompt(niche_name),
            tools=[CLASSIFY_SERIES_TOOL],
            tool_choice={"type": "tool", "name": "classify_series"},
            messages=[{"role": "user", "content": user}],
        )
        return self._extract(response)

    @staticmethod
    def _extract(response) -> list[dict]:
        """Pull the forced tool_use argument out of the response. With
        tool_choice pinned to classify_series there is no prose to parse."""
        for block in getattr(response, "content", []) or []:
            if getattr(block, "type", "") != "tool_use":
                continue
            data = block.input or {}
            items = data.get("classifications", [])
            return [c for c in items
                    if isinstance(c, dict) and c.get("series_ticker")]
        return []


def system_prompt_for(niche_name: str) -> Optional[str]:
    """The classification system prompt for a niche (always available now —
    the prompt is generated per niche rather than bundled)."""
    if niche_name in ("chess", "esports"):
        return _classify_system_prompt(niche_name)
    return None
