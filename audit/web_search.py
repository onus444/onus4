"""Controlled, intentional web search for the system (Sprint 9 §7).

The system already has access to Anthropic's server-side ``web_search`` tool; it
was deliberately disabled in some deployments. This wrapper turns it back on for
narrow, intentional use only — every call must declare a ``purpose``, and the
purpose is ENFORCED, not just logged: each purpose has its own rate limit and
cache TTL.

SRP: this is the single bounded interface for any AI component to look up a
specific fact. It reads/writes only ``store/`` (the memory cache + usage table)
and talks to the Anthropic client. It can be disabled wholesale with a config
flag — a deployment without the capability (or without an API key) keeps working,
every call just returns an empty, disabled result.
"""

from __future__ import annotations

import logging
from typing import Literal

from config import cfg_get

log = logging.getLogger(__name__)

Purpose = Literal[
    "event_registration",
    "roster_change",
    "breaking_news",
    "data_source_discovery",
    "auditor_verification",
]

# Per-purpose policy. ``limit`` calls per ``window_h`` hours within ``scope``;
# results cached for ``cache_h`` hours. ``scope`` names which context key keys
# the rate limit. ``auditor_verification`` is scoped globally with a 1h window so
# the hourly audit cadence yields the documented per-cycle cap.
#
# Sprint 10 §C1: the previous limits were so tight the AI kept hitting "budget
# exhausted" before it could use the tool for anything useful. A wasted search
# costs a fraction of a cent; a missed search that would have moved a prediction
# by >5% is a real cost. So the per-purpose caps are raised ~3-4x (event/roster
# 1→3, breaking_news 5→20 over its niche scope, data-source discovery 1→3,
# auditor 3→10 per cycle). Cache TTLs are UNCHANGED (24h / 6h / 1h) — fresher
# limits, same caching, so repeats are still cheap.
POLICY: dict[str, dict] = {
    "event_registration": {"limit": 3, "window_h": 24.0, "cache_h": 24.0,
                           "scope": "market_id"},
    "roster_change": {"limit": 3, "window_h": 24.0, "cache_h": 6.0,
                      "scope": "team"},
    "breaking_news": {"limit": 20, "window_h": 24.0, "cache_h": 1.0,
                      "scope": "niche"},
    "data_source_discovery": {"limit": 3, "window_h": 24.0 * 7, "cache_h": 24.0 * 7,
                              "scope": "category"},
    "auditor_verification": {"limit": 10, "window_h": 1.0, "cache_h": 1.0,
                             "scope": "global"},
}


class WebSearch:
    """Bounded web-search interface. Constructed once and shared."""

    def __init__(self, anthropic_client, memory, config) -> None:
        self.client = anthropic_client
        self.memory = memory
        self.config = config

    # Lazy client init so a deployment without the anthropic package / key still
    # imports and runs (the search just degrades to "not configured").
    def _get_client(self):
        if self.client is None:
            try:
                import anthropic
            except ImportError:
                return None
            self.client = anthropic.Anthropic()
        return self.client

    def enabled(self) -> bool:
        """Web search is on only when the config flag allows it. Defaults False
        so it stays off unless a deployment explicitly opts in."""
        return bool(cfg_get(self.config, "web_search_enabled", False))

    def search(self, query: str, context: dict, purpose: str) -> dict:
        """Execute (or serve from cache) a web search under the purpose policy.

        Returns a dict that always has a ``results`` list and a ``purpose``;
        it may also carry ``disabled`` / ``cached`` / ``rate_limited`` /
        ``error`` flags. Never raises — a search problem degrades gracefully."""
        policy = POLICY.get(purpose)
        if policy is None:
            return {"results": [], "purpose": purpose,
                    "error": f"unknown purpose {purpose!r}"}
        if not query:
            return {"results": [], "purpose": purpose, "error": "empty query"}
        if not self.enabled():
            return {"results": [], "purpose": purpose, "disabled": True,
                    "note": "web search disabled in this deployment"}

        scope_key = self._scope_key(policy["scope"], context)

        # 1. Cache (per purpose + scope + query).
        cached = self._get_cached(purpose, scope_key, query)
        if cached is not None:
            return {"results": cached, "purpose": purpose, "cached": True}

        # 2. Rate limit (enforced, not advisory).
        if self._rate_limited(purpose, scope_key, policy):
            log.info("web_search: rate limit hit for purpose=%s scope=%s",
                     purpose, scope_key)
            return {"results": [], "purpose": purpose, "rate_limited": True,
                    "note": (f"{purpose} limit of {policy['limit']} per "
                             f"{policy['window_h']}h reached for {scope_key}")}

        # 3. Execute.
        try:
            results = self._run_search(query)
        except Exception as exc:  # noqa: BLE001 — degrade gracefully
            log.warning("web_search: query failed (%s): %s", purpose, exc)
            return {"results": [], "purpose": purpose, "error": str(exc)}

        # 4. Record usage + cache.
        self._record_usage(purpose, scope_key)
        self._cache(purpose, scope_key, query, results, policy["cache_h"])
        return {"results": results, "purpose": purpose, "cached": False}

    # ------------------------------------------------------------- internals
    @staticmethod
    def _scope_key(scope: str, context: dict) -> str:
        if scope == "global":
            return "global"
        return str((context or {}).get(scope) or "global")

    def _rate_limited(self, purpose: str, scope_key: str, policy: dict) -> bool:
        if self.memory is None:
            return False
        import time
        since = time.time() - policy["window_h"] * 3600.0
        try:
            used = self.memory.count_web_search_usage(purpose, scope_key, since)
        except Exception:  # noqa: BLE001
            return False
        return used >= policy["limit"]

    def _record_usage(self, purpose: str, scope_key: str) -> None:
        if self.memory is None:
            return
        try:
            self.memory.record_web_search_usage(purpose, scope_key)
        except Exception:  # noqa: BLE001 — best-effort accounting
            pass

    def _get_cached(self, purpose: str, scope_key: str, query: str):
        if self.memory is None:
            return None
        try:
            return self.memory.get_cached_search(
                f"ws:{purpose}", scope_key, query)
        except Exception:  # noqa: BLE001
            return None

    def _cache(self, purpose: str, scope_key: str, query: str, results,
               ttl_hours: float) -> None:
        if self.memory is None:
            return
        try:
            self.memory.cache_search(f"ws:{purpose}", scope_key, query,
                                     results, ttl_hours=ttl_hours)
        except Exception:  # noqa: BLE001
            pass

    def _run_search(self, query: str) -> list:
        """Run the query through Anthropic's server-side web_search tool and
        return a list of ``{title, url, snippet}`` results. Best-effort parsing:
        any shape we don't recognize collapses to a single text summary."""
        client = self._get_client()
        if client is None:
            return []
        model = cfg_get(self.config, "ai_model", "claude-opus-4-8")
        max_uses = int(cfg_get(self.config, "web_search_max_uses", 3))
        resp = client.messages.create(
            model=model,
            max_tokens=1024,
            tools=[{"type": "web_search_20250305", "name": "web_search",
                    "max_uses": max_uses}],
            messages=[{"role": "user", "content": (
                "Search the web and report concise factual findings for: "
                f"{query}")}],
        )
        return self._parse_results(resp)

    @staticmethod
    def _parse_results(resp) -> list:
        """Extract web_search results + the model's summary text from a response,
        tolerant of SDK shape differences."""
        results: list = []
        summary_parts: list[str] = []
        for block in getattr(resp, "content", []) or []:
            btype = getattr(block, "type", "")
            if btype == "text":
                summary_parts.append(getattr(block, "text", ""))
            elif btype in ("web_search_tool_result", "web_search_result"):
                for item in getattr(block, "content", []) or []:
                    results.append({
                        "title": getattr(item, "title", "")
                        or (item.get("title", "") if isinstance(item, dict) else ""),
                        "url": getattr(item, "url", "")
                        or (item.get("url", "") if isinstance(item, dict) else ""),
                        "snippet": getattr(item, "encrypted_content", "")
                        or (item.get("snippet", "") if isinstance(item, dict)
                            else ""),
                    })
        summary = " ".join(p for p in summary_parts if p).strip()
        if summary:
            results.append({"title": "summary", "url": "", "snippet": summary})
        return results
