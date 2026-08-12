"""ESPN public (undocumented) API data source.

ESPN runs stable, unauthenticated REST endpoints that power their own apps. No
key, no signup. They cover MLB, NBA, NFL, NHL, NCAA, and soccer — so this is a
multi-sport, niche-agnostic source: the NFL niche can later pull injuries from
the SAME source with no changes, just a different ``sport``/``league`` in the
query. It contains NO MLB-specific logic; the MLB niche supplies ESPN team ids
(it owns that crosswalk in ``niches/mlb/known_teams.py``).

The endpoints are undocumented and may drift, so every parser is defensive: a
schema change degrades a method to an empty result, never a crash. The
highest-value endpoint for prediction is the per-team injury report.

Query kinds (the base get() path), all optionally scoped by ``sport``/``league``
(defaults baseball/mlb):
    scoreboard      — {kind:'scoreboard', date:'YYYYMMDD'?}  → today's/that day's games
    injuries        — {kind:'injuries', team_id}            → IL / day-to-day list
    depthchart      — {kind:'depthchart', team_id}          → depth chart entries
    probable_pitcher— {kind:'probable_pitcher', game_id}    → announced starters
    summary         — {kind:'summary', game_id}             → full game summary
                      (box score with per-player stat lines) as ONE passthrough
                      record; the consuming niche owns the sport's parsing
    roster          — {kind:'roster', team_id}              → team roster
                      passthrough (athlete ids/names/positions)
    gamelog         — {kind:'gamelog', athlete_id}          → athlete game-by-
                      game stat log passthrough (season rates + variance live
                      in the consuming niche's parser)

Reference endpoint list: https://github.com/pseudo-r/Public-ESPN-API
"""

from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import Any, Optional

from config import cfg_get
from data_sources.base import DataSource, SourceHealth

log = logging.getLogger(__name__)

_SITE = "https://site.api.espn.com/apis/site/v2/sports"
_CORE = "https://sports.core.api.espn.com/v2/sports"
_WEB = "https://site.web.api.espn.com/apis/common/v3/sports"

# Per-kind cache volatility: injuries change through the day; depth charts and
# finished schedules are stable.
_KIND_TTL = {
    "scoreboard": 600.0,        # 10 min
    "injuries": 300.0,          # 5 min — injuries update fast
    "depthchart": 3600.0,       # 1 h
    "probable_pitcher": 600.0,
    "summary": 300.0,           # box scores move while a game is live
    "roster": 3600.0,           # 1 h
    "gamelog": 1800.0,          # 30 min — one new row per game day at most
}


class ESPNSource(DataSource):
    name = "espn_api"
    description = (
        "ESPN public API (free, no key, multi-sport). Query: "
        "{kind:'scoreboard', date:'YYYYMMDD'?}, {kind:'injuries', team_id}, "
        "{kind:'depthchart', team_id}, or {kind:'probable_pitcher', game_id}. "
        "Optional sport/league (default baseball/mlb). Injuries return player, "
        "status (day-to-day, IL-10/15/60), and description."
    )
    min_request_interval = 1.0
    cache_ttl = 600.0
    # ESPN's edge REFUSES our identifying agent: verified live against
    # site.api.espn.com/.../wnba/scoreboard from the production host —
    #   "onus4/0.1 (research bot)" -> 403, 0 events
    #   "Mozilla/5.0"              -> 403, 0 events   (spoofing does NOT help)
    #   requests' own default      -> 200, full slate
    # so we send no custom agent here. This 403 was silently swallowed into an
    # empty slate, which read on the board as "no games today" for every ESPN
    # sport (WNBA, EPL) while the games plainly existed.
    user_agent = None

    def __init__(self, config=None) -> None:
        super().__init__()
        self.config = config
        self._injury_ttl = cfg_get(config, "espn_injury_cache_seconds", 300)
        self._default_ttl = cfg_get(config, "espn_cache_seconds", 600)

    def cache_ttl_for(self, query: dict) -> float:
        kind = query.get("kind", "scoreboard")
        if kind == "injuries":
            return self._injury_ttl
        return _KIND_TTL.get(kind, self._default_ttl)

    # ------------------------------------------------------- DataSource ABC
    def fetch(self, query: dict) -> Any:
        kind = query.get("kind", "scoreboard")
        sport = query.get("sport", "baseball")
        league = query.get("league", "mlb")
        base = f"{_SITE}/{sport}/{league}"
        if kind == "scoreboard":
            params = {}
            if query.get("date"):
                params["dates"] = str(query["date"]).replace("-", "")
            return {"kind": kind, "data": self._get_json(f"{base}/scoreboard",
                                                         params=params)}
        if kind == "injuries":
            tid = query.get("team_id")
            if not tid:
                raise ValueError("espn injuries query requires 'team_id'")
            return {"kind": kind, "team_id": tid,
                    "data": self._get_json(f"{base}/teams/{tid}/injuries")}
        if kind == "depthchart":
            tid = query.get("team_id")
            if not tid:
                raise ValueError("espn depthchart query requires 'team_id'")
            url = (f"{_CORE}/{sport}/leagues/{league}/teams/{tid}/depthcharts")
            return {"kind": kind, "team_id": tid, "data": self._get_json(url)}
        if kind == "probable_pitcher":
            gid = query.get("game_id")
            if not gid:
                raise ValueError("espn probable_pitcher query requires 'game_id'")
            return {"kind": kind, "game_id": gid,
                    "data": self._get_json(f"{base}/summary",
                                           params={"event": gid})}
        if kind == "summary":
            gid = query.get("game_id")
            if not gid:
                raise ValueError("espn summary query requires 'game_id'")
            return {"kind": kind, "game_id": gid,
                    "data": self._get_json(f"{base}/summary",
                                           params={"event": gid})}
        if kind == "roster":
            tid = query.get("team_id")
            if not tid:
                raise ValueError("espn roster query requires 'team_id'")
            return {"kind": kind, "team_id": tid,
                    "data": self._get_json(f"{base}/teams/{tid}/roster")}
        if kind == "gamelog":
            aid = query.get("athlete_id")
            if not aid:
                raise ValueError("espn gamelog query requires 'athlete_id'")
            url = f"{_WEB}/{sport}/{league}/athletes/{aid}/gamelog"
            return {"kind": kind, "athlete_id": aid,
                    "data": self._get_json(url)}
        raise ValueError(f"unknown espn query kind: {kind}")

    def normalize(self, raw: Any) -> list[dict]:
        if not isinstance(raw, dict):
            return []
        kind = raw.get("kind", "scoreboard")
        try:
            if kind == "scoreboard":
                return self._normalize_scoreboard(raw.get("data", {}) or {})
            if kind == "injuries":
                return self._normalize_injuries(raw)
            if kind == "depthchart":
                return self._normalize_depthchart(raw)
            if kind == "probable_pitcher":
                return self._normalize_probable_pitcher(raw)
            if kind in ("summary", "roster", "gamelog"):
                # Deep, sport-shaped payloads: pass through as ONE record; the
                # consuming niche owns its sport's parsing (the source stays a
                # dumb pipe), while get() still provides cache + throttle.
                return [{"source": "espn_api", "record_type": kind,
                         "payload": raw.get("data") or {},
                         **{k: raw[k] for k in ("game_id", "team_id",
                                                "athlete_id") if k in raw}}]
        except Exception as exc:  # noqa: BLE001 — a drift in the undocumented
            # schema degrades to no records, never crashes the niche.
            log.info("espn: normalize(%s) failed (schema drift?): %s", kind, exc)
        return []

    # ----------------------------------------------------------- parsers
    @staticmethod
    def _normalize_scoreboard(data: dict) -> list[dict]:
        out: list[dict] = []
        now = time.time()
        for ev in data.get("events", []) or []:
            comp = ((ev.get("competitions") or [{}])[0]) or {}
            competitors = comp.get("competitors", []) or []
            home = away = {}
            for c in competitors:
                if c.get("homeAway") == "home":
                    home = c
                elif c.get("homeAway") == "away":
                    away = c
            stype = ((ev.get("status") or {}).get("type") or {})
            status = stype.get("name", "")
            # A human status phrase when ESPN carries one (used as the postponed
            # reason: 'Postponed', sometimes with weather/venue detail). Absent
            # for a normal scheduled game.
            detail = (stype.get("detail") or stype.get("shortDetail")
                      or stype.get("description") or "")
            out.append({
                "source": "espn_api",
                "record_type": "game",
                "game_id": ev.get("id"),
                "game_datetime": ev.get("date"),
                "status": status,
                "status_detail": str(detail) or None,
                "home_team": (home.get("team") or {}).get("displayName"),
                "away_team": (away.get("team") or {}).get("displayName"),
                "home_team_id": (home.get("team") or {}).get("id"),
                "away_team_id": (away.get("team") or {}).get("id"),
                "home_score": home.get("score"),
                "away_score": away.get("score"),
                "fetched_at": now,
            })
        return out

    @staticmethod
    def _normalize_injuries(raw: dict) -> list[dict]:
        data = raw.get("data", {}) or {}
        now = time.time()
        out: list[dict] = []
        # ESPN nests injuries either as a flat ``injuries`` list or grouped per
        # athlete; tolerate both shapes.
        groups = data.get("injuries", []) or []
        for grp in groups:
            # Grouped shape: {athlete:{...}, injuries:[...]} OR a flat record.
            items = grp.get("injuries") if isinstance(grp.get("injuries"),
                                                      list) else [grp]
            grp_athlete = grp.get("athlete") or {}
            for it in items:
                athlete = it.get("athlete") or grp_athlete or {}
                status = (it.get("status")
                          or (it.get("type") or {}).get("description")
                          or it.get("shortComment") or "")
                detail = it.get("longComment") or it.get("details") \
                    or it.get("shortComment") or ""
                if isinstance(detail, dict):
                    detail = detail.get("detail") or detail.get("type") or ""
                out.append({
                    "source": "espn_api",
                    "record_type": "injury",
                    "team_id": raw.get("team_id"),
                    "player": athlete.get("displayName") or athlete.get("fullName"),
                    "position": ((athlete.get("position") or {}).get("abbreviation")
                                 if isinstance(athlete.get("position"), dict)
                                 else athlete.get("position")),
                    "status": str(status),
                    "description": str(detail)[:300],
                    "date": it.get("date"),
                    "fetched_at": now,
                })
        return out

    @staticmethod
    def _normalize_depthchart(raw: dict) -> list[dict]:
        data = raw.get("data", {}) or {}
        now = time.time()
        out: list[dict] = []
        for entry in (data.get("items", []) or []):
            positions = entry.get("positions", {}) or {}
            for pos_key, pos in positions.items():
                for athlete in (pos.get("athletes", []) or []):
                    ref = athlete.get("athlete") or {}
                    out.append({
                        "source": "espn_api",
                        "record_type": "depth_chart",
                        "team_id": raw.get("team_id"),
                        "position": (pos.get("position") or {}).get("abbreviation")
                        or pos_key,
                        "rank": athlete.get("rank"),
                        "player_ref": ref.get("$ref") or ref.get("id"),
                        "fetched_at": now,
                    })
        return out

    @staticmethod
    def _normalize_probable_pitcher(raw: dict) -> list[dict]:
        data = raw.get("data", {}) or {}
        now = time.time()
        out: list[dict] = []
        # Probable starters live under boxscore/teams or pickcenter depending on
        # game state; scan defensively for a probables block.
        for team in (data.get("probables", []) or []):
            athlete = team.get("athlete") or {}
            out.append({
                "source": "espn_api",
                "record_type": "probable_pitcher",
                "game_id": raw.get("game_id"),
                "team_id": (team.get("team") or {}).get("id"),
                "player": athlete.get("displayName") or athlete.get("fullName"),
                "player_id": athlete.get("id"),
                "fetched_at": now,
            })
        return out

    # ------------------------------------------------ convenience methods
    def get_scoreboard(self, date: str | None = None) -> list[dict]:
        """Games for ``date`` (YYYYMMDD or YYYY-MM-DD), or today. [] on failure."""
        query = {"kind": "scoreboard"}
        if date:
            query["date"] = date
        try:
            return self.get(query)
        except Exception as exc:  # noqa: BLE001
            log.info("espn: scoreboard fetch failed: %s", exc)
            return []

    def get_team_injuries(self, espn_team_id) -> list[dict]:
        """Current injury list for an ESPN team id: player, status (day-to-day,
        IL-10/15/60), description. [] on failure or unknown id."""
        if not espn_team_id:
            return []
        try:
            return self.get({"kind": "injuries", "team_id": espn_team_id})
        except Exception as exc:  # noqa: BLE001
            log.info("espn: injuries for team %s failed: %s", espn_team_id, exc)
            return []

    def get_team_depth_chart(self, espn_team_id) -> list[dict]:
        if not espn_team_id:
            return []
        try:
            return self.get({"kind": "depthchart", "team_id": espn_team_id})
        except Exception as exc:  # noqa: BLE001
            log.info("espn: depth chart for team %s failed: %s",
                     espn_team_id, exc)
            return []

    def get_probable_pitcher(self, game_id) -> list[dict]:
        if not game_id:
            return []
        try:
            return self.get({"kind": "probable_pitcher", "game_id": game_id})
        except Exception as exc:  # noqa: BLE001
            log.info("espn: probable pitcher for game %s failed: %s",
                     game_id, exc)
            return []

    def get_game_summary(self, game_id, sport: str = "baseball",
                         league: str = "mlb") -> dict:
        """One game's full summary payload (box score with per-player stat
        lines), for any sport. {} on failure — the consuming niche's parser
        owns the sport-specific shape."""
        if not game_id:
            return {}
        try:
            recs = self.get({"kind": "summary", "game_id": game_id,
                             "sport": sport, "league": league})
            return (recs[0].get("payload") or {}) if recs else {}
        except Exception as exc:  # noqa: BLE001
            log.info("espn: summary for game %s failed: %s", game_id, exc)
            return {}

    def get_team_roster(self, team_id, sport: str = "baseball",
                        league: str = "mlb") -> dict:
        """One team's roster payload (athlete ids/names/positions), any sport.
        {} on failure."""
        if not team_id:
            return {}
        try:
            recs = self.get({"kind": "roster", "team_id": team_id,
                             "sport": sport, "league": league})
            return (recs[0].get("payload") or {}) if recs else {}
        except Exception as exc:  # noqa: BLE001
            log.info("espn: roster for team %s failed: %s", team_id, exc)
            return {}

    def get_athlete_gamelog(self, athlete_id, sport: str = "baseball",
                            league: str = "mlb") -> dict:
        """One athlete's game-by-game stat log payload, any sport. {} on
        failure. Season rates and variance are the consuming niche's math."""
        if not athlete_id:
            return {}
        try:
            recs = self.get({"kind": "gamelog", "athlete_id": athlete_id,
                             "sport": sport, "league": league})
            return (recs[0].get("payload") or {}) if recs else {}
        except Exception as exc:  # noqa: BLE001
            log.info("espn: gamelog for athlete %s failed: %s", athlete_id, exc)
            return {}

    # -------------------------------------------------------------- health
    def health_check(self) -> SourceHealth:
        """Probe the MLB scoreboard (a small, always-present endpoint). Never
        raises — an unreachable/changed API degrades the source so the niche
        drops the injury/depth features rather than crashing."""
        start = time.time()
        try:
            self.get({"kind": "scoreboard"})
            ms = (time.time() - start) * 1000
            return SourceHealth(self.name, True, ms, detail="scoreboard OK",
                                last_success_at=time.time())
        except Exception as exc:  # noqa: BLE001 — health checks must not raise
            ms = (time.time() - start) * 1000
            return SourceHealth(self.name, False, ms, detail=str(exc)[:200])

    def health_query(self) -> dict:
        return {"kind": "scoreboard"}
