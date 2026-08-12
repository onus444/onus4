"""DataSource ABC: dumb pipes with caching, rate limiting, and health checks.

Sources fetch raw payloads, normalize them into plain dict records, and report
their own health. They contain NO prediction logic — a source that starts
"helping" the model is a layering bug.

Caching + rate limiting live here in the base class so every source gets them
for free and behaves politely toward public APIs by construction.
"""

from __future__ import annotations

import abc
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Optional

import requests

log = logging.getLogger(__name__)


@dataclass
class SourceHealth:
    name: str
    healthy: bool
    latency_ms: float = 0.0
    detail: str = ""
    checked_at: float = field(default_factory=time.time)
    last_success_at: float = 0.0


class DataSource(abc.ABC):
    """Plugin boundary for data sources.

    Subclasses implement ``fetch(query) -> raw`` and
    ``normalize(raw) -> list[dict]``. Callers use :meth:`get`, which wires in
    cache and rate limiting. ``describe()`` is what the AI orchestrator sees
    when deciding which source to pull — write it for the model.
    """

    name: str = "abstract"
    description: str = ""               # surfaced to the AI orchestrator
    min_request_interval: float = 1.0   # seconds between live HTTP calls
    cache_ttl: float = 300.0            # seconds
    # How we identify ourselves. Honest by default. A source sets this to None
    # when the upstream edge REFUSES a custom agent (see ESPNSource) — requests'
    # own default is then left in place rather than spoofing a browser.
    user_agent: str | None = "onus4/0.1 (research bot)"

    def __init__(self) -> None:
        self._cache: dict[str, tuple[float, list[dict]]] = {}
        self._lock = threading.Lock()
        self._last_request_at = 0.0
        self._last_success_at = 0.0
        self._session = requests.Session()
        if self.user_agent is not None:
            self._session.headers["User-Agent"] = self.user_agent

    # ------------------------------------------------------------------ API
    @abc.abstractmethod
    def fetch(self, query: dict) -> Any:
        """Fetch raw data for a query. May hit the network."""

    @abc.abstractmethod
    def normalize(self, raw: Any) -> list[dict]:
        """Turn a raw payload into a list of flat, JSON-safe records."""

    def cache_ttl_for(self, query: dict) -> float:
        """Per-query cache TTL; sources with endpoints of very different
        volatility (ratings vs live pairings) override this."""
        return self.cache_ttl

    def get(self, query: dict | None = None) -> list[dict]:
        """Cached, rate-limited fetch+normalize. The only entry point callers
        should use."""
        query = query or {}
        key = json.dumps(query, sort_keys=True, default=str)
        now = time.time()
        with self._lock:
            hit = self._cache.get(key)
            if hit and now - hit[0] < self.cache_ttl_for(query):
                return hit[1]
        self._throttle()
        raw = self.fetch(query)
        records = self.normalize(raw)
        self._last_success_at = time.time()
        with self._lock:
            self._cache[key] = (time.time(), records)
        return records

    def health_check(self) -> SourceHealth:
        """Default: run a tiny fetch and time it. Subclasses can override
        with a cheaper endpoint."""
        start = time.time()
        try:
            self.get(self.health_query())
            ms = (time.time() - start) * 1000
            return SourceHealth(self.name, True, ms,
                                last_success_at=self._last_success_at)
        except Exception as exc:  # noqa: BLE001 — health checks must not raise
            ms = (time.time() - start) * 1000
            return SourceHealth(self.name, False, ms, detail=str(exc),
                                last_success_at=self._last_success_at)

    def health_query(self) -> dict:
        """A minimal query suitable for health checking."""
        return {}

    def describe(self) -> dict:
        """Schema-ish summary for the AI orchestrator's tool listing."""
        return {"name": self.name, "description": self.description}

    # ------------------------------------------------------------- helpers
    def _throttle(self) -> None:
        with self._lock:
            now = time.time()
            wait = self.min_request_interval - (now - self._last_request_at)
            # Reserve our slot before sleeping so concurrent callers queue up
            # behind us instead of all firing at once.
            self._last_request_at = now + max(0.0, wait)
        if wait > 0:
            time.sleep(wait)

    def _get_json(self, url: str, params: dict | None = None,
                  headers: dict | None = None, timeout: float = 15.0) -> Any:
        resp = self._session.get(url, params=params, headers=headers, timeout=timeout)
        resp.raise_for_status()
        return resp.json()
