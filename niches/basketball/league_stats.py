"""League-stats adapter — assemble the per-stat environment from every provider.

Single responsibility: the I/O seam between the pure ``stat_env`` math and the
three places per-stat defense numbers can come from, in priority order:

  1. the official WNBA Stats API (``wnba_stats_api`` source): per-team OPPONENT
     per-game tables — the richest, cheapest read (one cached call);
  2. the ESPN box-total fallback: allowed-per-game accumulated from the finals
     we already sweep, each game's totals fetched ONCE ever and persisted in
     system_state (works even where stats.wnba.com throttles cloud IPs);
  3. RotoWire's defense-vs-position page for the positional refinement.

Also exposes the other stats-API reads the package consumes: each team's OWN
per-stat per-game totals (usage-shift denominators) and per-player usage rates
(usage-weighted absorption). Everything degrades to empty → neutral factors.
"""

from __future__ import annotations

import logging

from data_sources import get_source
from niches.basketball.stat_env import build_stat_env, norm_team

log = logging.getLogger(__name__)

# Persistent once-per-game box-total cache (the ESPN fallback's memory).
_BOX_TOTALS_KEY = "wnba_box_totals_v1"
# At most this many NEW box fetches per env build — bounds a cold start's cost.
_MAX_BOX_FETCHES = 6
# Keep the persistent cache bounded (a season is ~264 games).
_MAX_CACHED_GAMES = 400

_STATS_COLS = {"pts": "OPP_PTS", "reb": "OPP_REB", "ast": "OPP_AST",
               "fg3m": "OPP_FG3M"}
_BASE_COLS = {"pts": "PTS", "reb": "REB", "ast": "AST", "fg3m": "FG3M"}


class LeagueStats:
    """One league's stats-provider bundle. Sources resolve lazily by name so a
    disabled/absent source is just an empty read."""

    def __init__(self, league, memory=None) -> None:
        self.league = league
        self.memory = memory

    # ------------------------------------------------------------ stat env
    def stat_env(self, data, finals: list) -> dict:
        """The per-stat environment for ``stat_opponent_factor``: official
        opponent tables when reachable, else ESPN box-total accumulation over
        ``finals`` (the recent final games the niche already fetched), plus the
        RotoWire positional table when it parses."""
        allowed, gp = self._official_allowed()
        if not allowed:
            allowed, gp = self._espn_allowed(data, finals)
        return build_stat_env(allowed=allowed, games_played=gp,
                              dvp=self._dvp())

    def _official_allowed(self) -> tuple[dict, dict]:
        rows = self._rows("wnba_stats_api", {"kind": "team_opponent"})
        allowed: dict = {}
        gp: dict = {}
        for r in rows:
            name = norm_team(r.get("TEAM_NAME"))
            if not name:
                continue
            rec = {}
            for key, col in _STATS_COLS.items():
                if r.get(col) is not None:
                    rec[key] = float(r[col])
            if rec:
                allowed[name] = rec
                gp[name] = int(r.get("GP") or 0)
        return allowed, gp

    def _espn_allowed(self, data, finals: list) -> tuple[dict, dict]:
        """Allowed-per-game accumulated from final games' box totals: what team
        B collected against team A is what A allowed. Each game's totals are
        fetched once ever (persisted), so a warm season costs nothing."""
        cache = self._load_box_cache()
        fetched = 0
        for g in finals or []:
            gid = str(g.get("game_id") or "")
            if not gid or gid in cache:
                continue
            if fetched >= _MAX_BOX_FETCHES or data is None:
                continue
            fetched += 1
            try:
                totals = data.box_team_totals(gid)
            except Exception:  # noqa: BLE001 — one box ≠ lose the env
                totals = {}
            entry = _cache_entry(g, totals)
            if entry:
                cache[gid] = entry
        if fetched:
            self._save_box_cache(cache)
        acc: dict = {}
        for entry in cache.values():
            for side, other in (("home", "away"), ("away", "home")):
                name = norm_team((entry.get(side) or {}).get("name"))
                opp_totals = (entry.get(other) or {}).get("totals") or {}
                if not name or not opp_totals:
                    continue
                slot = acc.setdefault(name, {"gp": 0, "pts": 0.0, "reb": 0.0,
                                             "ast": 0.0, "fg3m": 0.0})
                slot["gp"] += 1
                for key in ("pts", "reb", "ast", "fg3m"):
                    slot[key] += float(opp_totals.get(key) or 0.0)
        allowed = {name: {k: round(s[k] / s["gp"], 2)
                          for k in ("pts", "reb", "ast", "fg3m")}
                   for name, s in acc.items() if s["gp"] > 0}
        return allowed, {name: s["gp"] for name, s in acc.items()}

    def _dvp(self) -> dict:
        rows = self._rows("rotowire_wnba", {})
        dvp: dict = {}
        for r in rows:
            team, pos = r.get("team"), r.get("position")
            if not team or not pos:
                continue
            slot = dvp.setdefault(norm_team(team), {}).setdefault(pos, {})
            for key in ("pts", "reb", "ast", "fg3m"):
                if r.get(key) is not None:
                    slot[key] = float(r[key])
        return dvp

    # -------------------------------------------------- team/player reads
    def team_base(self) -> dict:
        """Each team's OWN per-stat per-game production ({name: {pts,reb,ast,
        fg3m}}) — the usage-shift denominators. Official table first; when the
        stats API is dark (cloud-IP throttling), the SAME persistent box-total
        cache the allowed-side fallback fills carries it — each side's own
        totals instead of its opponent's."""
        out: dict = {}
        for r in self._rows("wnba_stats_api", {"kind": "team_base"}):
            name = norm_team(r.get("TEAM_NAME"))
            if not name:
                continue
            rec = {k: float(r[c]) for k, c in _BASE_COLS.items()
                   if r.get(c) is not None}
            if rec:
                out[name] = rec
        return out or self._espn_team_base()

    def _espn_team_base(self) -> dict:
        acc: dict = {}
        for entry in self._load_box_cache().values():
            for side in ("home", "away"):
                name = norm_team((entry.get(side) or {}).get("name"))
                totals = (entry.get(side) or {}).get("totals") or {}
                if not name or not totals:
                    continue
                slot = acc.setdefault(name, {"gp": 0, "pts": 0.0, "reb": 0.0,
                                             "ast": 0.0, "fg3m": 0.0})
                slot["gp"] += 1
                for key in ("pts", "reb", "ast", "fg3m"):
                    slot[key] += float(totals.get(key) or 0.0)
        return {name: {k: round(s[k] / s["gp"], 2)
                       for k in ("pts", "reb", "ast", "fg3m")}
                for name, s in acc.items() if s["gp"] >= 3}

    def player_usage(self) -> dict:
        """{normalized player name: USG_PCT} — how much of their team's
        possessions a player uses; weights who absorbs a vacated share."""
        out: dict = {}
        for r in self._rows("wnba_stats_api", {"kind": "player_advanced"}):
            name = " ".join(str(r.get("PLAYER_NAME") or "").lower().split())
            usg = r.get("USG_PCT")
            if name and usg is not None:
                try:
                    out[name] = float(usg)
                except (TypeError, ValueError):
                    continue
        return out

    # ------------------------------------------------------------ plumbing
    def _rows(self, source_name: str, query: dict) -> list[dict]:
        try:
            src = get_source(source_name)
        except Exception:  # noqa: BLE001
            src = None
        if src is None:
            return []
        try:
            return src.get(query) or []
        except Exception as exc:  # noqa: BLE001 — dark source → neutral
            log.info("league_stats: %s read failed: %s", source_name, exc)
            return []

    def _load_box_cache(self) -> dict:
        if self.memory is None:
            return {}
        try:
            raw = self.memory.system.get_system_state(_BOX_TOTALS_KEY)
        except Exception:  # noqa: BLE001
            return {}
        return dict(raw) if isinstance(raw, dict) else {}

    def _save_box_cache(self, cache: dict) -> None:
        if self.memory is None:
            return
        if len(cache) > _MAX_CACHED_GAMES:      # oldest-inserted fall off
            for stale in list(cache.keys())[:len(cache) - _MAX_CACHED_GAMES]:
                cache.pop(stale, None)
        try:
            self.memory.system.set_system_state(_BOX_TOTALS_KEY, cache)
        except Exception:  # noqa: BLE001 — cache persistence is best-effort
            log.exception("league_stats: box cache save failed")


def _int(v):
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _cache_entry(game: dict, totals: dict) -> dict | None:
    """One final's cached shape: each side's name + box totals, points backed
    by the scoreboard score (more reliable than summing lines)."""
    home_id = _int(game.get("home_team_id"))
    away_id = _int(game.get("away_team_id"))
    if home_id is None or away_id is None:
        return None
    sides = {}
    for side, tid, score in (("home", home_id, game.get("home_score")),
                             ("away", away_id, game.get("away_score"))):
        t = dict(totals.get(tid) or {})
        try:
            if score is not None and str(score) != "":
                t["pts"] = float(score)
        except (TypeError, ValueError):
            pass
        if not t:
            return None                    # box not readable — retry later
        sides[side] = {"name": game.get(f"{side}_team"), "totals": t}
    return sides
