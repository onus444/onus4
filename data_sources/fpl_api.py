"""Official Fantasy Premier League API — the EPL model's anchor substrate.

Free, keyless, official (fantasy.premierleague.com/api). What it feeds:

- ``bootstrap``: every player with season totals AND the advanced rates the
  models price from — minutes, goals, assists, xG, xA, xGI — plus the
  availability signal (status flag + human news text + chance-of-playing),
  position, team, and the gameweek calendar (deadlines = the slate rhythm).
  Prior-season values persist through preseason → the epoch-1 priors.
- ``element_summary``: one player's per-gameweek history (minutes, goals,
  assists, xG/xA per match) — the recency/rotation read and a settlement
  backup for stats ESPN's box may lack.
- ``fixtures``: the season's fixture list with kickoffs and team ids — the
  congestion factor's raw material.

Dumb pipe: fetch + defensively normalize into plain dicts; no prediction
logic, no factor math (a source that starts "helping" the model is a layering
bug). Cached politely — the FPL API is a public free service.
"""

from __future__ import annotations

import logging
from typing import Any

import requests

from data_sources.base import DataSource, SourceHealth

log = logging.getLogger(__name__)

_BASE = "https://fantasy.premierleague.com/api"
_UA = {"User-Agent": "Mozilla/5.0 (onus4)"}

# FPL status flags → the availability vocabulary the niche speaks.
#   a=available, d=doubtful, i=injured, s=suspended, u=unavailable/left,
#   n=not in squad
_STATUS = {"a": "active", "d": "questionable", "i": "out", "s": "out",
           "u": "out", "n": "out"}


class FPLSource(DataSource):
    name = "fpl_api"
    description = (
        "Official Fantasy Premier League API (free, keyless). Query kinds: "
        "{'kind': 'bootstrap'} → player records (minutes/goals/assists/"
        "xG/xA/xGI/status/news/position/team) + teams + gameweeks; "
        "{'kind': 'element_summary', 'player_id': N} → per-gameweek rows; "
        "{'kind': 'fixtures'} → season fixture list.")
    # Bootstrap moves slowly (prices/news refresh); an hour is polite + fresh
    # enough for a pregame model.
    cache_ttl = 3600.0

    def __init__(self, config=None) -> None:
        super().__init__()
        self._session = requests.Session()
        self._session.headers.update(_UA)

    def cache_ttl_for(self, query: dict) -> float:
        kind = (query or {}).get("kind")
        if kind == "fixtures":
            return 6 * 3600.0            # barely moves day-to-day
        if kind == "element_summary":
            # Read for COMPLETED-season history, which changes once a year.
            # This is ~560 one-per-player requests, so caching it hard is what
            # makes the multi-season prior store affordable at all.
            return 24 * 3600.0
        return self.cache_ttl

    def fetch(self, query: dict) -> Any:
        kind = (query or {}).get("kind", "bootstrap")
        if kind == "bootstrap":
            return {"kind": kind, "data": self._get("/bootstrap-static/")}
        if kind == "element_summary":
            pid = (query or {}).get("player_id")
            if not pid:
                return {"kind": kind, "data": None}
            return {"kind": kind, "player_id": int(pid),
                    "data": self._get(f"/element-summary/{int(pid)}/")}
        if kind == "fixtures":
            return {"kind": kind, "data": self._get("/fixtures/")}
        return {"kind": kind, "data": None}

    # ------------------------------------------------------------ normalize
    def normalize(self, raw: Any) -> list[dict]:
        """Plain records, defensively parsed (a missing field is None, never a
        crash). Bootstrap yields ``record_type``-tagged rows: 'player',
        'team', 'gameweek'. element_summary yields 'player_gw' rows; fixtures
        yields 'fixture' rows."""
        if not isinstance(raw, dict) or raw.get("data") is None:
            return []
        kind, data = raw.get("kind"), raw["data"]
        if kind == "bootstrap":
            return self._normalize_bootstrap(data)
        if kind == "element_summary":
            return self._normalize_summary(data, raw.get("player_id"))
        if kind == "fixtures":
            return [self._fixture(f) for f in data or []
                    if isinstance(f, dict)]
        return []

    @staticmethod
    def _normalize_bootstrap(data: dict) -> list[dict]:
        out: list[dict] = []
        positions = {int(t.get("id")): t.get("singular_name_short")
                     for t in data.get("element_types") or []
                     if t.get("id") is not None}
        for t in data.get("teams") or []:
            out.append({"record_type": "team", "team_id": t.get("id"),
                        "name": t.get("name"),
                        "short_name": t.get("short_name")})
        for e in data.get("events") or []:
            out.append({"record_type": "gameweek", "gw": e.get("id"),
                        "name": e.get("name"),
                        "deadline_time": e.get("deadline_time"),
                        "finished": bool(e.get("finished"))})
        for p in data.get("elements") or []:
            out.append({
                "record_type": "player",
                "player_id": p.get("id"),
                "player": (f"{p.get('first_name', '')} "
                           f"{p.get('second_name', '')}").strip()
                or p.get("web_name"),
                "web_name": p.get("web_name"),
                "team_id": p.get("team"),
                "position": positions.get(_int(p.get("element_type")) or -1),
                "minutes": _int(p.get("minutes")),
                "starts": _int(p.get("starts")),
                "goals": _int(p.get("goals_scored")),
                "assists": _int(p.get("assists")),
                "xg": _num(p.get("expected_goals")),
                "xa": _num(p.get("expected_assists")),
                "xgi": _num(p.get("expected_goal_involvements")),
                "saves": _int(p.get("saves")),
                # A shot on target is either saved or scored, so saves +
                # goals_conceded is a keeper's shots-faced denominator — his
                # own save rate, with no new source and no scraping.
                "goals_conceded": _int(p.get("goals_conceded")),
                "clean_sheets": _int(p.get("clean_sheets")),
                # Availability: the flag, the human note, and the club's
                # stated chance — soccer's injury report.
                "availability": _STATUS.get(str(p.get("status") or "a"),
                                            "active"),
                "news": p.get("news") or None,
                "chance_next": _int(p.get("chance_of_playing_next_round")),
                # The club's PUBLISHED set-piece orders (None = no duty) —
                # the exact role read niches.soccer.roles turns into flags.
                "penalties_order": _int(p.get("penalties_order")),
                "direct_freekicks_order":
                    _int(p.get("direct_freekicks_order")),
                "corners_and_indirect_freekicks_order":
                    _int(p.get("corners_and_indirect_freekicks_order")),
            })
        return out

    @staticmethod
    def _normalize_summary(data: dict, player_id) -> list[dict]:
        rows = []
        for h in (data or {}).get("history") or []:
            rows.append({
                "record_type": "player_gw", "player_id": player_id,
                "gw": h.get("round"), "fixture_id": h.get("fixture"),
                "was_home": bool(h.get("was_home")),
                "opponent_team_id": h.get("opponent_team"),
                "minutes": _int(h.get("minutes")),
                "goals": _int(h.get("goals_scored")),
                "assists": _int(h.get("assists")),
                "saves": _int(h.get("saves")),
                "xg": _num(h.get("expected_goals")),
                "xa": _num(h.get("expected_assists")),
                "kickoff_time": h.get("kickoff_time"),
            })
        for h in (data or {}).get("history_past") or []:
            rows.append({
                "record_type": "player_season", "player_id": player_id,
                "season": h.get("season_name"),
                "minutes": _int(h.get("minutes")),
                "goals": _int(h.get("goals_scored")),
                "assists": _int(h.get("assists")),
                "saves": _int(h.get("saves")),
                "xg": _num(h.get("expected_goals")),
                "xa": _num(h.get("expected_assists")),
            })
        return rows

    @staticmethod
    def _fixture(f: dict) -> dict:
        return {"record_type": "fixture", "fixture_id": f.get("id"),
                "gw": f.get("event"), "kickoff_time": f.get("kickoff_time"),
                "home_team_id": f.get("team_h"),
                "away_team_id": f.get("team_a"),
                "finished": bool(f.get("finished")),
                "home_difficulty": f.get("team_h_difficulty"),
                "away_difficulty": f.get("team_a_difficulty")}

    # --------------------------------------------------------------- plumbing
    def _get(self, path: str) -> dict | list | None:
        try:
            resp = self._session.get(f"{_BASE}{path}", timeout=20.0)
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:  # noqa: BLE001 — a dead feed ≠ a crash
            log.info("fpl_api: fetch %s failed: %s", path, exc)
            return None

    def health_check(self) -> SourceHealth:
        import time as _t
        t0 = _t.time()
        data = self._get("/bootstrap-static/")
        ok = isinstance(data, dict) and bool(data.get("elements"))
        return SourceHealth(name=self.name, healthy=ok,
                            latency_ms=(_t.time() - t0) * 1000.0,
                            detail="players loaded" if ok else "no elements")

    def health_query(self) -> dict:
        return {"kind": "bootstrap"}


def _int(v):
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None
