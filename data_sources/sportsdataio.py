"""SportsDataIO MLB — GATED data source (https://sportsdata.io).

Built and registered so the integration is ready, but DISABLED by default. The
reason is specific and important: the SportsDataIO free trial returns SCRAMBLED
numeric data — scores, stats, and odds are randomly perturbed 5-20% — while only
schedules, teams, and player names are real. Feeding scrambled numbers into a
model would silently poison predictions, so this source refuses to emit any
numeric stat/odds field until ``sportsdataio_enabled`` is flipped True (which an
operator does only with a PAID production key).

Two operating modes:
  - DISABLED (default): every fetch returns a ``disabled`` marker; the niche
    behaves exactly as if the source did not exist.
  - IDENTITY-ONLY (``sportsdataio_allow_identity_only=True``): the source serves
    ONLY the non-scrambled identity feeds (teams, players) to enrich the
    cross-source identity crosswalk, and still blocks every numeric feed.
  - ENABLED (``sportsdataio_enabled=True``, paid key): all feeds available.

A dumb pipe — it maps provider records to flat dicts and never predicts.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from config import cfg_get
from data_sources.base import DataSource, SourceHealth

log = logging.getLogger(__name__)

# Feeds whose fields are real even on the scrambled free trial.
IDENTITY_KINDS = frozenset({"teams", "players"})


class SportsDataIOSource(DataSource):
    name = "sportsdataio"
    description = (
        "SportsDataIO MLB data (GATED). Identity feeds {kind: 'teams'} and "
        "{kind: 'players'} return real team/player crosswalk records. Numeric "
        "stat and odds feeds are BLOCKED until a paid key is configured "
        "(sportsdataio_enabled=True), because the free trial scrambles all "
        "numeric values 5-20%. Off by default."
    )
    min_request_interval = 1.0
    cache_ttl = 3600.0

    def __init__(self, config=None, memory=None) -> None:
        super().__init__()
        self.base_url = cfg_get(config, "sportsdataio_api_base",
                                "https://api.sportsdata.io/v3/mlb").rstrip("/")
        self.api_key = cfg_get(config, "sportsdataio_api_key", "")
        self.has_key = bool(self.api_key)
        self.enabled = bool(cfg_get(config, "sportsdataio_enabled", False))
        self.allow_identity_only = bool(
            cfg_get(config, "sportsdataio_allow_identity_only", False))
        self.cache_ttl = float(cfg_get(config, "sportsdataio_cache_seconds",
                                       3600.0))
        if self.api_key:
            self._session.headers["Ocp-Apim-Subscription-Key"] = self.api_key

    # ------------------------------------------------------------------
    def _kind_allowed(self, kind: str) -> bool:
        """Identity kinds are allowed when enabled OR explicitly identity-only;
        numeric kinds only when fully enabled (paid, unscrambled)."""
        if kind in IDENTITY_KINDS:
            return self.enabled or self.allow_identity_only
        return self.enabled

    def fetch(self, query: dict) -> Any:
        kind = (query or {}).get("kind", "teams")
        if not self.has_key:
            return {"backend": "nokey", "data": []}
        if not self._kind_allowed(kind):
            # Numeric feed requested while trialing → refuse to serve scrambled
            # numbers; identity feed while fully disabled → behave as absent.
            reason = "scrambled_blocked" if kind not in IDENTITY_KINDS \
                else "disabled"
            return {"backend": reason, "kind": kind, "data": []}
        url = self._url_for(kind)
        if url is None:
            return {"backend": "unsupported", "kind": kind, "data": []}
        try:
            data = self._get_json(url)
        except Exception as exc:  # noqa: BLE001 — a dead feed ≠ a crash
            log.info("sportsdataio: fetch %s failed: %s", kind, exc)
            return {"backend": "error", "kind": kind, "data": [],
                    "detail": str(exc)[:200]}
        return {"backend": "api", "kind": kind, "data": data}

    def _url_for(self, kind: str) -> str | None:
        if kind == "teams":
            return f"{self.base_url}/scores/json/teams"
        if kind == "players":
            return f"{self.base_url}/scores/json/Players"
        return None

    def normalize(self, raw: Any) -> list[dict]:
        if not isinstance(raw, dict) or raw.get("backend") != "api":
            return []
        kind = raw.get("kind")
        now = time.time()
        if kind == "teams":
            return [self._team_record(t, now) for t in raw.get("data", []) or []]
        if kind == "players":
            return [self._player_record(p, now)
                    for p in raw.get("data", []) or []]
        return []

    @staticmethod
    def _team_record(t: dict, now: float) -> dict:
        return {
            "source": "sportsdataio",
            "record_type": "team_identity",
            "sportsdataio_team_id": t.get("TeamID"),
            "key": t.get("Key"),
            "city": t.get("City"),
            "name": t.get("Name"),
            "fetched_at": now,
        }

    @staticmethod
    def _player_record(p: dict, now: float) -> dict:
        first = p.get("FirstName") or ""
        last = p.get("LastName") or ""
        return {
            "source": "sportsdataio",
            "record_type": "player_identity",
            "sportsdataio_id": p.get("PlayerID"),
            "display_name": (f"{first} {last}").strip(),
            "team_key": p.get("Team"),
            "position": p.get("Position"),
            "status": p.get("Status"),
            "fetched_at": now,
        }

    def health_check(self) -> SourceHealth:
        if not self.has_key:
            return SourceHealth(self.name, False, 0.0,
                                detail="no SPORTSDATAIO_API_KEY")
        if not self.enabled and not self.allow_identity_only:
            return SourceHealth(
                self.name, False, 0.0,
                detail="gated: free-trial data is scrambled; enable only with a "
                       "paid key (sportsdataio_enabled)")
        mode = "full" if self.enabled else "identity-only"
        return SourceHealth(self.name, True, 0.0,
                            detail=f"sportsdataio active ({mode})",
                            last_success_at=self._last_success_at)
