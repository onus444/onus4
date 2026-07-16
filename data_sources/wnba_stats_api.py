"""Official WNBA Stats API (stats.wnba.com) — the league's own numbers, free.

Single responsibility: fetch and flatten the stats.wnba.com JSON endpoints (the
same infrastructure as stats.nba.com, LeagueID '10', no API key). This is the
richest untapped substrate for basketball props: real per-team OPPONENT stats
(rebounds/assists/threes ALLOWED per game — the per-stat defense read the
points-only environment couldn't see), advanced team stats (PACE, ratings),
player advanced stats (USG%), and per-game officials.

Audited endpoint coverage (all exposed as query kinds so nothing needs a second
wiring pass later):
    team_opponent   — leaguedashteamstats MeasureType=Opponent: per-game OPP_PTS,
                      OPP_REB, OPP_AST, OPP_FG3M, OPP_FG3A, OPP_FG_PCT, ... per team
    team_base       — MeasureType=Base: each team's OWN per-game PTS/REB/AST/FG3M
                      (the usage-shift denominators)
    team_advanced   — MeasureType=Advanced: PACE, OFF_RATING, DEF_RATING, REB_PCT
    player_advanced — leaguedashplayerstats MeasureType=Advanced: USG_PCT,
                      TS_PCT, PACE per player (usage-weighted absorption)
    officials       — boxscoresummaryv2 Officials for one game id (accumulates a
                      referee book for a future tendencies layer)

Ops note: like stats.nba.com, this host is known to throttle/black-hole some
cloud data-center IPs. Everything here degrades to [] on timeout/refusal — the
consuming factor modules then stay neutral (1.0) and the ESPN box-total fallback
carries the per-stat environment instead. The probe script reports reachability.

No key, no signup, no env var. Rows are flattened {header: value} dicts.
"""

from __future__ import annotations

import logging
import time
from datetime import date
from typing import Any

from config import cfg_get
from data_sources.base import DataSource, SourceHealth

log = logging.getLogger(__name__)

_BASE = "https://stats.wnba.com/stats"
_LEAGUE_ID = "10"                       # WNBA (NBA=00, G-League=20)

# The header set the host requires — requests without them get hung/403'd.
_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/124.0 Safari/537.36"),
    "Referer": "https://stats.wnba.com/",
    "Origin": "https://stats.wnba.com",
    "Accept": "application/json, text/plain, */*",
    "x-nba-stats-origin": "stats",
    "x-nba-stats-token": "true",
}

_MEASURE_BY_KIND = {
    "team_opponent": ("leaguedashteamstats", "Opponent"),
    "team_base": ("leaguedashteamstats", "Base"),
    "team_advanced": ("leaguedashteamstats", "Advanced"),
    "player_advanced": ("leaguedashplayerstats", "Advanced"),
}

# League dashboards move slowly (one game a night per team); officials never.
_KIND_TTL = {
    "team_opponent": 3600.0,
    "team_base": 3600.0,
    "team_advanced": 3600.0,
    "player_advanced": 3600.0,
    "officials": 86400.0,
}


class WNBAStatsAPISource(DataSource):
    name = "wnba_stats_api"
    description = (
        "Official WNBA Stats API (stats.wnba.com, free, no key). Query kinds: "
        "team_opponent / team_base / team_advanced / player_advanced "
        "(league dashboards, optional season), officials {game_id}. Flattened "
        "{header: value} rows; [] on any failure (cloud IPs may be throttled "
        "by the host — consumers stay neutral)."
    )
    min_request_interval = 1.5
    cache_ttl = 3600.0

    def __init__(self, config=None) -> None:
        super().__init__()
        self.config = config
        self._timeout = float(cfg_get(config, "wnba_stats_timeout_seconds", 8.0))

    def cache_ttl_for(self, query: dict) -> float:
        return _KIND_TTL.get((query or {}).get("kind", ""), 3600.0)

    # ------------------------------------------------------- DataSource ABC
    def fetch(self, query: dict) -> Any:
        kind = (query or {}).get("kind", "team_opponent")
        season = str(query.get("season") or _current_season())
        if kind in _MEASURE_BY_KIND:
            endpoint, measure = _MEASURE_BY_KIND[kind]
            params = {
                "LeagueID": _LEAGUE_ID, "Season": season,
                "SeasonType": "Regular Season", "MeasureType": measure,
                "PerMode": "PerGame", "PaceAdjust": "N", "PlusMinus": "N",
                "Rank": "N", "Outcome": "", "Location": "", "Month": "0",
                "SeasonSegment": "", "DateFrom": "", "DateTo": "",
                "OpponentTeamID": "0", "VsConference": "", "VsDivision": "",
                "GameSegment": "", "Period": "0", "LastNGames": "0",
                "TeamID": "0", "Conference": "", "Division": "",
                "GameScope": "", "PlayerExperience": "", "PlayerPosition": "",
                "StarterBench": "", "TwoWay": "0", "PORound": "0",
                "ShotClockRange": "",
            }
            return {"kind": kind, "data": self._get(f"{_BASE}/{endpoint}",
                                                    params)}
        if kind == "officials":
            gid = query.get("game_id")
            if not gid:
                raise ValueError("officials query requires 'game_id'")
            return {"kind": kind, "game_id": gid,
                    "data": self._get(f"{_BASE}/boxscoresummaryv2",
                                      {"GameID": str(gid)})}
        raise ValueError(f"unknown wnba_stats query kind: {kind}")

    def normalize(self, raw: Any) -> list[dict]:
        if not isinstance(raw, dict):
            return []
        kind = raw.get("kind", "")
        data = raw.get("data")
        if not isinstance(data, dict):
            return []
        try:
            want = "Officials" if kind == "officials" else None
            rows = _flatten_result_set(data, name=want)
            now = time.time()
            for r in rows:
                r["source"] = self.name
                r["record_type"] = kind
                r["fetched_at"] = now
                if kind == "officials":
                    r["game_id"] = raw.get("game_id")
            return rows
        except Exception as exc:  # noqa: BLE001 — schema drift → no records
            log.info("wnba_stats: normalize(%s) failed: %s", kind, exc)
            return []

    # ------------------------------------------------------------ plumbing
    def _get(self, url: str, params: dict) -> dict:
        """One GET with the required headers + a short timeout (the host
        black-holes some cloud IPs — hang briefly, then degrade)."""
        try:
            resp = self._session.get(url, params=params, headers=_HEADERS,
                                     timeout=self._timeout)
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:  # noqa: BLE001 — a dead host ≠ a crash
            log.info("wnba_stats: fetch failed (%s): %s", url, str(exc)[:120])
            return {}

    def health_check(self) -> SourceHealth:
        start = time.time()
        try:
            rows = self.get({"kind": "team_advanced"})
            ms = (time.time() - start) * 1000
            if rows:
                return SourceHealth(self.name, True, ms,
                                    detail=f"{len(rows)} team rows",
                                    last_success_at=time.time())
            return SourceHealth(self.name, False, ms,
                                detail="no rows (host may throttle this IP); "
                                       "consumers stay neutral")
        except Exception as exc:  # noqa: BLE001
            return SourceHealth(self.name, False,
                                (time.time() - start) * 1000,
                                detail=str(exc)[:200])

    def health_query(self) -> dict:
        return {"kind": "team_advanced"}


def _current_season() -> str:
    """The WNBA season label — a single calendar year (the season runs
    May–October, so the current year is the season all year long)."""
    return str(date.today().year)


def _flatten_result_set(payload: dict, name: str | None = None) -> list[dict]:
    """{header: value} dicts from a stats.wnba.com resultSet — the named one,
    or the first non-empty. Tolerates both ``resultSets`` and ``resultSet``."""
    sets_ = payload.get("resultSets") or payload.get("resultSet") or []
    if isinstance(sets_, dict):
        sets_ = [sets_]
    chosen = None
    for rs in sets_:
        if not isinstance(rs, dict):
            continue
        if name and str(rs.get("name") or "") != name:
            continue
        if rs.get("rowSet"):
            chosen = rs
            break
        chosen = chosen or rs
    if not chosen:
        return []
    headers = [str(h) for h in (chosen.get("headers") or [])]
    return [dict(zip(headers, row)) for row in (chosen.get("rowSet") or [])
            if isinstance(row, (list, tuple))]
