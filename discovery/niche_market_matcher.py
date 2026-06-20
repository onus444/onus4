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
from engine.llm_client import LLMClient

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


# Fallback scope statements when a niche doesn't supply its own. Real niches
# pass ``scope_definition`` (see niches/*/niche.py); these keep the prompt
# strict even for a minimal niche.
_FALLBACK_SCOPE = {
    "chess": ("High-level chess match and tournament outcomes (Titled Tuesday, "
              "FIDE World Championship, Grand Chess Tour, Chess Olympiad, FIDE "
              "rating markets). Excludes all other games and sports."),
    "cs2": ("Only Counter-Strike 2 (CS2) professional match outcomes. "
            "Excludes other esports (League of Legends, Valorant, Dota 2, "
            "Call of Duty, Overwatch) — out of scope for this niche "
            "version. Also excludes AI/tech rankings (coding model "
            "benchmarks), corporate event markets (Tesla deliveries), and "
            "non-game tournaments."),
    "mlb": ("Major League Baseball SINGLE-GAME PLAYER PROPS ONLY, quoted as "
            "'at least N' (Kalshi 'N+'): a starting pitcher's strikeouts, a "
            "batter's hits, home runs, total bases, or hits+runs+RBIs. Excludes "
            "game/series/match winners, run totals, spreads, first-5-innings, "
            "season-long leader/award/futures markets, all other sports and "
            "leagues, and non-player markets."),
}


def _classify_system_prompt(niche_name: str,
                            scope_definition: Optional[str] = None) -> str:
    """The Sprint 5 strict series-scoping prompt (section 5c). The niche-specific
    scope statement is the key: each niche declares exactly what's in and out of
    scope, and the model classifies conservatively against it."""
    scope = scope_definition or _FALLBACK_SCOPE.get(
        niche_name, f"Markets about {niche_name}.")
    return (
        f"You are classifying Kalshi prediction market series for the "
        f"{niche_name} niche of an autonomous prediction system. Be "
        f"conservative: false positives waste compute and pollute the niche "
        f"channel. When uncertain, classify as no_match.\n\n"
        f"The niche definition is:\n{scope}\n\n"
        f"For each series, classify it as is_match=true ONLY if the series "
        f"clearly fits the above definition with confidence >= 0.85. For "
        f"everything else, is_match=false.\n\n"
        f"Provide:\n"
        f"- series_ticker: the input ticker\n"
        f"- is_match: boolean\n"
        f"- confidence: 0.0-1.0 (only return true when >= 0.85)\n"
        f"- reasoning: one sentence explaining the call. This goes into "
        f"permanent memory and will explain to a human reviewer why the system "
        f"did or didn't include this series.\n\n"
        f"Respond ONLY through the classify_series tool. No prose."
    )


class NicheMarketMatcher:
    """One-batch LLM series classifier shared across niches."""

    def __init__(self, config, llm=None) -> None:
        self.config = config
        # The shared, cache-aware model client. Series classification is a
        # trivial labelling task — it runs on the fast (Haiku) tier.
        self.llm = llm or LLMClient(config)

    # Back-compat shim: tests historically set ``m._client = FakeClient(...)``.
    # Route that through the shared LLMClient's inner client.
    @property
    def _client(self):
        return self.llm._client

    @_client.setter
    def _client(self, value):
        self.llm._client = value

    @property
    def enabled(self) -> bool:
        return bool(cfg_get(self.config, "ai_enabled", False))

    def classify_series(self, niche_name: str, series: list[dict],
                        budget=None,
                        scope_definition: Optional[str] = None) -> list[dict]:
        """Classify ``series`` (``[{series_ticker, title, category}]``) for
        ``niche_name`` against the niche's ``scope_definition`` (the strict
        in/out-of-scope statement; falls back to a built-in if not supplied).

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
                out.extend(self._classify_batch(niche_name, batch,
                                                scope_definition))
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
    def _classify_batch(self, niche_name: str, batch: list[dict],
                        scope_definition: Optional[str] = None) -> list[dict]:
        max_tokens = cfg_get(self.config, "ai_max_tokens", 2000)

        lines = "\n".join(
            f"{s.get('series_ticker', '')} | {s.get('title', '')} | "
            f"{s.get('category', '')}" for s in batch)
        user = (f"Classify each of these Kalshi series for the {niche_name} "
                f"niche:\n\n{lines}")

        response, _ = self.llm.create(
            "discovery", max_tokens=max_tokens,
            system=_classify_system_prompt(niche_name, scope_definition),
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
    if niche_name in ("chess", "cs2", "mlb"):
        return _classify_system_prompt(niche_name)
    return None
