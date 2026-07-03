"""PyBaseball data source — Baseball Reference + FanGraphs + Baseball Savant.

One library (``pybaseball``) wraps three rich, free baseball-analytics sources.
This wrapper turns its pandas DataFrames into plain JSON-safe dicts so the rest
of onus4 never sees a DataFrame, and caches aggressively to disk because the
first call to many pybaseball functions takes 2-5s (HTTP + HTML-table parsing)
and we don't want every restart to re-pay that.

Single responsibility: provide structured baseball stats and report health. It
holds NO niche logic — no Kalshi tickers, no KNOWN_TEAMS, no prediction math.
It speaks team abbreviations and player names the caller supplies. (It is
baseball-shaped by nature — pybaseball is a baseball library — but it is not
*MLB-niche*-coupled: it knows nothing about how the MLB niche prices markets.)

Lazy import: ``import pybaseball`` happens INSIDE methods, never at module top,
so a missing or broken library degrades the source to ``healthy=False`` and
every accessor returns an empty result — other code paths keep running.

The exact pybaseball function surface (``team_pitching`` vs ``pitching_stats``,
``park_factors``, ``split_stats``) varies by version, so every call goes through
``getattr`` and is wrapped: an absent or renamed function degrades to an empty
result rather than crashing. Verify the surface once the library is installed.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
import unicodedata
from datetime import datetime
from typing import Any, Callable, Optional

from config import cfg_get
from data_sources.base import DataSource, SourceHealth

log = logging.getLogger(__name__)

# How long a FAILED season-leaderboard fetch is held before another attempt — the
# circuit-breaker cooldown that prevents a blocked source (e.g. a 403) from being
# re-hit once per player. Short enough to recover quickly when the source returns.
_LEADERBOARD_FAIL_TTL = 300.0


def _first_nonempty(*frames):
    """The first DataFrame that is present and non-empty, else None.

    A DataFrame has no truth value, so ``df_a or df_b`` raises ``ValueError:
    The truth value of a DataFrame is ambiguous``. Every pybaseball accessor
    that tries a primary function and falls back to an alternate must pick the
    first usable frame through this helper, never ``or``.
    """
    for df in frames:
        if df is None:
            continue
        empty = getattr(df, "empty", None)
        if empty is True:
            continue
        return df
    return None


class PyBaseballSource(DataSource):
    name = "pybaseball_source"
    description = (
        "PyBaseball (FanGraphs/Baseball-Reference/Statcast, free, no key). "
        "Query: {kind:'park_factors', season}, {kind:'team_pitching', "
        "team_abbr, season}, {kind:'team_batting', team_abbr, season}, "
        "{kind:'pitcher_advanced', player_name}, or {kind:'splits', team_abbr, "
        "split_type}. Advanced pitcher stats (FIP, xFIP, SIERA) are far more "
        "predictive than ERA for short windows."
    )
    # The library does its own HTTP; we only gate our own occasional misses.
    min_request_interval = 0.0
    cache_ttl = 21600.0

    def __init__(self, config=None) -> None:
        super().__init__()
        self.config = config
        self._ttl_park = cfg_get(config,
                                 "pybaseball_cache_park_factors_seconds", 86400)
        self._ttl_team = cfg_get(config,
                                 "pybaseball_cache_team_stats_seconds", 21600)
        self._ttl_player = cfg_get(config,
                                   "pybaseball_cache_player_stats_seconds", 21600)
        self._ttl_splits = cfg_get(config,
                                   "pybaseball_cache_splits_seconds", 86400)
        self._cache_dir = cfg_get(config, "pybaseball_cache_dir",
                                  os.path.join(".cache", "pybaseball"))
        # In-process memo on top of the disk cache, so repeat lookups within a
        # scan cycle don't even touch the filesystem.
        self._memo: dict[str, tuple[float, Any]] = {}
        # Season leaderboards are identical across players, so they're fetched
        # ONCE and shared. Each entry is (fetched_at, ttl, records); a failed
        # fetch is held briefly under a short TTL (the circuit breaker) so a
        # blocked/down source is not re-hit per player. ``_lb_ok`` records the
        # last outcome per leaderboard for the data-health surface.
        self._lb_memo: dict[str, tuple[float, float, list]] = {}
        self._lb_ok: dict[str, bool] = {}

    # ------------------------------------------------------- lazy import
    def _pyb(self):
        """Import pybaseball lazily. None (with a logged warning) when the
        library is missing or broken — callers degrade to empty results."""
        try:
            import pybaseball  # type: ignore
            return pybaseball
        except Exception as exc:  # noqa: BLE001 — ImportError or broken transitive dep
            log.warning("pybaseball not importable: %s", exc)
            return None

    @property
    def available(self) -> bool:
        return self._pyb() is not None

    @staticmethod
    def _current_season() -> int:
        return datetime.now().year

    # ------------------------------------------------- shared leaderboards
    def _leaderboard(self, name: str, fetch: Callable[[], Any]) -> list[dict]:
        """A season leaderboard fetched ONCE and shared across every player that
        reads it. Success is cached long (player-stats TTL) on disk + memo; a
        FAILURE (source blocked/down/empty) is negative-cached in-memory under a
        short TTL — the circuit breaker that turns a per-player 403 storm into one
        attempt per cooldown. Returns [] on failure; never raises. Records the
        outcome in ``_lb_ok`` so the data-health surface can report it."""
        now = time.time()
        hit = self._lb_memo.get(name)
        if hit and now - hit[0] < hit[1]:
            return hit[2]
        path = self._cache_path(f"leaderboard:{name}")
        disk = self._read_disk(path, self._ttl_player, now)
        if disk:
            self._lb_memo[name] = (now, self._ttl_player, disk)
            self._lb_ok[name] = True
            return disk
        try:
            recs = self._df_records(fetch())
        except Exception as exc:  # noqa: BLE001 — a dead leaderboard ≠ a crash
            log.info("pybaseball leaderboard %s failed: %s", name, exc)
            recs = []
        self._lb_ok[name] = bool(recs)
        if recs:
            self._lb_memo[name] = (now, self._ttl_player, recs)
            self._write_disk(path, recs)
        else:
            # Circuit open: hold the empty briefly so we don't re-hit per player.
            self._lb_memo[name] = (now, _LEADERBOARD_FAIL_TTL, [])
        return recs

    def leaderboard_ok(self, name: str) -> Optional[bool]:
        """The last fetch outcome for a named leaderboard (True/False), or None if
        it hasn't been consulted this run — read by the data-health surface."""
        return self._lb_ok.get(name)

    def statcast_ok(self) -> Optional[bool]:
        """The headline Statcast-health signal: did the batter expected-stats
        leaderboard last fetch OK? True (in), False (blocked/down), or None (not
        consulted yet this run). Read by the per-game data-health line."""
        return self._lb_ok.get(
            f"statcast_batter_expected_stats:{self._current_season()}")

    # ------------------------------------------------------- disk cache
    def _disk_cached(self, key: str, ttl: float, producer: Callable[[], Any]):
        """Memoize ``producer()`` under ``key`` for ``ttl`` seconds, backed by a
        JSON file on disk so the cost survives restarts. The producer must
        return a JSON-safe value (dict/list/scalar)."""
        now = time.time()
        hit = self._memo.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
        path = self._cache_path(key)
        disk = self._read_disk(path, ttl, now)
        if disk is not None:
            self._memo[key] = (now, disk)
            return disk
        value = producer()
        self._memo[key] = (now, value)
        self._write_disk(path, value)
        return value

    def _cache_path(self, key: str) -> str:
        digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
        return os.path.join(self._cache_dir, f"{digest}.json")

    @staticmethod
    def _read_disk(path: str, ttl: float, now: float):
        try:
            if not os.path.exists(path):
                return None
            if now - os.path.getmtime(path) >= ttl:
                return None
            with open(path, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except Exception as exc:  # noqa: BLE001 — a bad cache file is just a miss
            log.debug("pybaseball: disk cache read failed for %s: %s", path, exc)
            return None

    def _write_disk(self, path: str, value) -> None:
        try:
            os.makedirs(self._cache_dir, exist_ok=True)
            tmp = f"{path}.tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(value, fh, default=str)
            os.replace(tmp, path)
        except Exception as exc:  # noqa: BLE001 — caching is best-effort
            log.debug("pybaseball: disk cache write failed for %s: %s", path, exc)

    # ------------------------------------------------------- DataFrame helpers
    @staticmethod
    def _df_records(df) -> list[dict]:
        """Convert a pandas DataFrame to a list of JSON-safe dicts. Empty list
        for None/empty/exotic inputs."""
        if df is None:
            return []
        try:
            records = df.to_dict(orient="records")
        except Exception:  # noqa: BLE001 — not a DataFrame, or no .to_dict
            return []
        return [_jsonify_row(r) for r in records]

    def _call(self, fn_name: str, *args, **kwargs):
        """Invoke a pybaseball function by name, defensively. None when the
        library or the function is unavailable, or the call raised."""
        pyb = self._pyb()
        if pyb is None:
            return None
        fn = getattr(pyb, fn_name, None)
        if fn is None:
            log.info("pybaseball: function %r not available in this version",
                     fn_name)
            return None
        try:
            return fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 — a dead call ≠ a crash
            log.info("pybaseball: %s(%s) failed: %s", fn_name, args, exc)
            return None

    # ------------------------------------------------------- public accessors
    def get_park_factors(self, season: int | None = None) -> dict:
        """``{stadium_or_team: run_factor}`` (≈100 = league average). {} when
        unavailable. Cached 24h — park factors are stable through the season."""
        season = season or self._current_season()

        def _produce() -> dict:
            df = self._call("park_factors", season)
            recs = self._df_records(df)
            out: dict[str, float] = {}
            for r in recs:
                key = (r.get("Team") or r.get("team") or r.get("Name")
                       or r.get("venue") or r.get("Venue"))
                factor = (r.get("Runs") or r.get("runs") or r.get("R")
                          or r.get("index") or r.get("Index") or r.get("PF"))
                if key is not None and factor is not None:
                    out[str(key)] = _to_float(factor)
            return out

        return self._disk_cached(f"park_factors:{season}", self._ttl_park,
                                 _produce)

    def get_team_pitching_stats(self, team_abbr: str,
                                season: int | None = None) -> dict:
        """Team pitching: FIP, xFIP, SIERA, ERA, K%, BB%, WHIP. {} when absent."""
        season = season or self._current_season()

        def _produce() -> dict:
            df = _first_nonempty(self._call("team_pitching", season),
                                 self._call("pitching_stats", season))
            row = _find_team_row(self._df_records(df), team_abbr)
            if not row:
                return {}
            return {
                "team": team_abbr, "season": season,
                "ERA": _to_float(row.get("ERA")),
                "FIP": _to_float(row.get("FIP")),
                "xFIP": _to_float(row.get("xFIP")),
                "SIERA": _to_float(row.get("SIERA")),
                "WHIP": _to_float(row.get("WHIP")),
                "K_pct": _pct(row.get("K%")),
                "BB_pct": _pct(row.get("BB%")),
                "WAR": _to_float(row.get("WAR")),
            }

        return self._disk_cached(f"team_pitching:{team_abbr}:{season}",
                                 self._ttl_team, _produce)

    def get_team_batting_stats(self, team_abbr: str,
                               season: int | None = None) -> dict:
        """Team batting: OPS, wOBA, wRC+, OBP, SLG. {} when absent."""
        season = season or self._current_season()

        def _produce() -> dict:
            df = _first_nonempty(self._call("team_batting", season),
                                 self._call("batting_stats", season))
            row = _find_team_row(self._df_records(df), team_abbr)
            if not row:
                return {}
            return {
                "team": team_abbr, "season": season,
                "OPS": _to_float(row.get("OPS")),
                "OBP": _to_float(row.get("OBP")),
                "SLG": _to_float(row.get("SLG")),
                "wOBA": _to_float(row.get("wOBA")),
                "wRC_plus": _to_float(row.get("wRC+")),
                "WAR": _to_float(row.get("WAR")),
            }

        return self._disk_cached(f"team_batting:{team_abbr}:{season}",
                                 self._ttl_team, _produce)

    def _season_pitching_records(self, season: int) -> list[dict]:
        """Every qualified-and-unqualified pitcher's FanGraphs row for a season,
        cached ONCE (the table is identical across players). Per-name lookups
        then match against this in-memory table, so (a) a name miss is never
        memoized as a permanent per-player failure — it simply re-matches next
        call and resolves the moment matching improves or the pitcher appears —
        and (b) we don't re-download the table for every starter on the slate."""
        def _produce() -> list[dict]:
            df = _first_nonempty(self._call("pitching_stats", season, season,
                                            qual=0),
                                 self._call("pitching_stats", season))
            return self._df_records(df) or []

        return self._disk_cached(f"pitching_table:{season}", self._ttl_player,
                                 _produce) or []

    def get_pitcher_advanced(self, player_name: str,
                             season: int | None = None) -> Optional[dict]:
        """A starter's advanced stats from FanGraphs: FIP, xFIP, SIERA, K%, BB%,
        ERA. None when unavailable or no name given — the model then skips the
        FIP refinement and falls back to ERA. Matched against the cached season
        table with accent/suffix/initial tolerance, so common name-spelling
        drift (José vs Jose, 'F. Peralta' vs 'Freddy Peralta', Jr./II suffixes)
        no longer drops the single most predictive game-level signal."""
        if not player_name:
            return None
        season = season or self._current_season()
        row = _find_name_row(self._season_pitching_records(season), player_name)
        if not row:
            log.info("pybaseball: no FanGraphs row matched pitcher %r (season "
                     "%s)", player_name, season)
            return None
        return {
            "player_name": player_name, "season": season,
            "ERA": _to_float(row.get("ERA")),
            "FIP": _to_float(row.get("FIP")),
            "xFIP": _to_float(row.get("xFIP")),
            "xERA": _to_float(row.get("xERA")),
            "SIERA": _to_float(row.get("SIERA")),
            "K_pct": _pct(row.get("K%")),
            "BB_pct": _pct(row.get("BB%")),
            "IP": _to_float(row.get("IP")),
        }

    def get_team_splits(self, team_abbr: str, split_type: str = "platoon",
                        season: int | None = None) -> dict:
        """Team splits (platoon vs LHP/RHP, home/away). {} when unavailable —
        ``split_stats`` is not present in every pybaseball version, so this
        degrades cleanly. Cached 24h."""
        season = season or self._current_season()

        def _produce() -> dict:
            df = self._call("team_batting", season, split=split_type) \
                if _accepts_split(self._pyb(), "team_batting") else None
            recs = self._df_records(df)
            row = _find_team_row(recs, team_abbr)
            if not row:
                return {"team": team_abbr, "split_type": split_type,
                        "available": False}
            return {"team": team_abbr, "split_type": split_type,
                    "available": True,
                    "OPS": _to_float(row.get("OPS")),
                    "wOBA": _to_float(row.get("wOBA")),
                    "wRC_plus": _to_float(row.get("wRC+"))}

        return self._disk_cached(f"splits:{team_abbr}:{split_type}:{season}",
                                 self._ttl_splits, _produce)

    # Named Savant leaderboards (origin of the expected stats), shared once each.
    def _savant_board(self, fn_name: str, season: int, **kwargs) -> list[dict]:
        """A Savant leaderboard, fetched once and shared. ``kwargs`` (e.g. a low
        ``minPA``) widen the board to include part-time hitters who'd otherwise be
        dropped — the main driver of 'thin Statcast' angles. Version-safe: if the
        installed pybaseball doesn't accept a kwarg, it falls back to the default
        call rather than going dark."""
        pyb = self._pyb()
        if pyb is None:
            return []
        fn = getattr(pyb, fn_name, None)
        if not callable(fn):
            return []

        def _fetch():
            try:
                return fn(season, **kwargs)
            except TypeError:
                return fn(season)

        return self._leaderboard(f"{fn_name}:{season}", _fetch)

    def get_batter_statcast_profile(self, player_name: str,
                                    season: int | None = None) -> dict:
        """Expected-contact profile for a hitter: ``xba``, ``xslg``, ``xwoba``,
        ``iso``, ``barrel_pct``, ``hard_hit_pct``, ``avg_exit_velo``. Sourced from
        Baseball Savant's expected-stats + exit-velocity leaderboards (the ORIGIN
        of xBA/xSLG/barrel, and not the FanGraphs endpoint that gets blocked); {}
        when unavailable. The expected slash line (xBA/xSLG) is the single richest
        hit and total-base signal."""
        season = season or self._current_season()
        xrow = _find_savant_row(
            self._savant_board("statcast_batter_expected_stats", season,
                               minPA=1),
            player_name)
        brow = _find_savant_row(
            self._savant_board("statcast_batter_exitvelo_barrels", season,
                               minBBE=1),
            player_name)
        if not xrow and not brow:
            return {}
        xba = _to_float(xrow.get("est_ba"))
        xslg = _to_float(xrow.get("est_slg"))
        return {
            "player": player_name,
            "season": season,
            # Expected (skill) rates — the mean-reversion-correct signal.
            "xba": xba,
            "xslg": xslg,
            "xwoba": _to_float(xrow.get("est_woba")),
            # Observed (surface) rates — the market often prices THESE; the gap
            # vs expected is the regression edge (see niches/mlb/regression.py).
            "obs_ba": _to_float(xrow.get("ba")),
            "obs_slg": _to_float(xrow.get("slg")),
            "obs_woba": _to_float(xrow.get("woba")),
            "pa": _to_float(xrow.get("pa")),
            "iso": (xslg - xba) if (xslg is not None and xba is not None)
            else None,
            # Power / contact quality (HR + total-base signal).
            "barrel_pct": _savant_pct(brow.get("brl_percent")),
            "barrel_per_pa": _savant_pct(brow.get("brl_pa")),
            "hard_hit_pct": _savant_pct(brow.get("ev95percent")
                                        or brow.get("hard_hit_percent")),
            "sweet_spot_pct": _savant_pct(brow.get("anglesweetspotpercent")),
            "avg_exit_velo": _to_float(brow.get("avg_hit_speed")),
            "avg_hr_distance": _to_float(brow.get("avg_hr_distance")),
        }

    def get_pitcher_statcast_profile(self, player_name: str,
                                     season: int | None = None) -> dict:
        """Pitcher expected-contact profile from Baseball Savant's pitcher
        expected-stats leaderboard: ``xwoba`` (and the slash-against). {} when
        unavailable. Note: CSW%/whiff% are not on this Savant board, so the K
        prop's Statcast factor degrades to neutral — its primary signal is the
        Stats API K/9, which is unaffected."""
        season = season or self._current_season()
        row = _find_savant_row(
            self._savant_board("statcast_pitcher_expected_stats", season,
                               minPA=1),
            player_name)
        if not row:
            return {}
        return {
            "player": player_name,
            "season": season,
            # Expected (skill) contact-against — and the observed line + ERA/xERA
            # so a pitcher's luck (ERA vs xERA) is available to matchup quality.
            "xwoba": _to_float(row.get("est_woba")),
            "xba": _to_float(row.get("est_ba")),
            "xslg": _to_float(row.get("est_slg")),
            "obs_woba": _to_float(row.get("woba")),
            "era": _to_float(row.get("era")),
            "xera": _to_float(row.get("xera")),
        }

    def warm_leaderboards(self, season: int | None = None) -> dict:
        """Pre-fetch the shared season leaderboards the prop enrichment reads
        (batter/pitcher expected stats, exit-velo barrels, sprint speed) so the
        first angle build of a session hits hot data instead of a cold 2-5s
        scrape or an open circuit breaker. Each board is fetched once and shared
        across every player. Returns ``{board_name: rows_loaded}``; a blocked or
        missing board is simply 0 (never raises) — the models degrade per-call as
        before. Idempotent and cheap after the first call (disk + memo cached)."""
        season = season or self._current_season()
        boards = {
            "statcast_batter_expected_stats": {"minPA": 1},
            "statcast_batter_exitvelo_barrels": {"minBBE": 1},
            "statcast_pitcher_expected_stats": {"minPA": 1},
            "statcast_sprint_speed": {"min_opp": 5},
        }
        loaded: dict[str, int] = {}
        for name, kwargs in boards.items():
            try:
                loaded[name] = len(self._savant_board(name, season, **kwargs))
            except Exception as exc:  # noqa: BLE001 — warming is best-effort
                log.info("pybaseball warm: %s failed: %s", name, exc)
                loaded[name] = 0
        return loaded

    def get_sprint_speed(self, player_name: str,
                         season: int | None = None) -> dict:
        """A runner's Baseball Savant sprint speed (ft/s, ~27 = league average,
        30+ elite) plus home-to-first time: ``{sprint_speed_fps, hp_to_1b}``, or
        ``{}`` when unavailable. Sourced from the ``statcast_sprint_speed``
        leaderboard, fetched once per season and shared across every player
        (same shared-board caching as the expected-stats calls). A low
        ``min_opp`` widens the board to part-time runners. Dumb pipe — the
        stolen-base enrichment does the factor math."""
        if not player_name:
            return {}
        season = season or self._current_season()
        row = _find_savant_row(
            self._savant_board("statcast_sprint_speed", season, min_opp=5),
            player_name)
        if not row:
            return {}
        speed = _to_float(row.get("sprint_speed"))
        if speed is None:
            return {}
        return {
            "player": player_name,
            "season": season,
            "sprint_speed_fps": speed,
            "hp_to_1b": _to_float(row.get("hp_to_1b")),
        }

    def _arsenal_records(self, season: int) -> list[dict]:
        """Every pitcher's per-pitch-type Statcast arsenal row for a season,
        cached once (the leaderboard is identical across players). Degrades to []
        when the pybaseball arsenal function is absent in this version."""
        def _produce() -> list[dict]:
            df = _first_nonempty(
                self._call("statcast_pitcher_arsenal_stats", season),
                self._call("statcast_pitcher_pitch_arsenal", season))
            return self._df_records(df) or []

        return self._disk_cached(f"arsenal:{season}", self._ttl_player,
                                 _produce) or []

    def get_pitcher_arsenal(self, player_name: str,
                            season: int | None = None) -> dict:
        """A pitcher's arsenal as ``{pitch_type: {usage, whiff_pct, k_pct}}``,
        or ``{}`` when unavailable (library/function/season missing, or no row
        matched). Dumb pipe — the pitch_mix module does the matchup math. Usage
        and whiff are fractions in [0,1]."""
        if not player_name:
            return {}
        season = season or self._current_season()
        recs = self._arsenal_records(season)
        if not recs:
            return {}
        want = _norm_name(player_name)
        out: dict = {}
        for r in recs:
            if _arsenal_norm_name(r) != want:
                continue
            pt = r.get("pitch_type") or r.get("pitch_name")
            if not pt:
                continue
            out[str(pt)] = {
                "usage": _pct(r.get("pitch_usage") or r.get("pitch_usage_pct")
                              or r.get("usage")),
                "whiff_pct": _pct(r.get("whiff_percent") or r.get("whiff_pct")),
                "k_pct": _pct(r.get("k_percent") or r.get("k_pct")),
            }
        return out

    def get_batter_pitch_type_rates(self, player_name: str,
                                    season: int | None = None) -> dict:
        """A hitter's per-pitch-type performance as ``{pitch_type: {whiff_pct,
        run_value}}``, or ``{}`` when unavailable. Best-effort — the underlying
        ``statcast_batter_*`` arsenal function is not in every pybaseball
        version, so this degrades cleanly and the pitch_mix layer falls back."""
        if not player_name:
            return {}
        season = season or self._current_season()

        def _produce() -> list[dict]:
            df = _first_nonempty(
                self._call("statcast_batter_pitch_arsenal", season),
                self._call("statcast_batter_arsenal_stats", season))
            return self._df_records(df) or []

        recs = self._disk_cached(f"batter_arsenal:{season}", self._ttl_player,
                                 _produce) or []
        if not recs:
            return {}
        want = _norm_name(player_name)
        out: dict = {}
        for r in recs:
            if _arsenal_norm_name(r) != want:
                continue
            pt = r.get("pitch_type") or r.get("pitch_name")
            if not pt:
                continue
            out[str(pt)] = {
                "whiff_pct": _pct(r.get("whiff_percent") or r.get("whiff_pct")),
                "run_value": _to_float(r.get("run_value")
                                       or r.get("run_value_per_100")),
            }
        return out

    # ------------------------------------------------------- DataSource ABC
    def fetch(self, query: dict) -> Any:
        """Generic get() entry (used by the AI's fetch_data tool). Routes each
        kind to the cached accessor above and tags the result for normalize."""
        kind = query.get("kind", "park_factors")
        season = query.get("season")
        if kind == "park_factors":
            return {"kind": kind, "data": self.get_park_factors(season)}
        if kind == "team_pitching":
            return {"kind": kind,
                    "data": self.get_team_pitching_stats(
                        query.get("team_abbr", ""), season)}
        if kind == "team_batting":
            return {"kind": kind,
                    "data": self.get_team_batting_stats(
                        query.get("team_abbr", ""), season)}
        if kind == "pitcher_advanced":
            return {"kind": kind,
                    "data": self.get_pitcher_advanced(
                        query.get("player_name", ""), season)}
        if kind == "splits":
            return {"kind": kind,
                    "data": self.get_team_splits(
                        query.get("team_abbr", ""),
                        query.get("split_type", "platoon"), season)}
        return {"kind": kind, "data": None}

    def normalize(self, raw: Any) -> list[dict]:
        if not isinstance(raw, dict):
            return []
        data = raw.get("data")
        if data is None:
            return []
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            # park_factors is a flat mapping; everything else is one record.
            if raw.get("kind") == "park_factors":
                return [{"stadium": k, "run_factor": v} for k, v in data.items()]
            return [data]
        return []

    # -------------------------------------------------------------- health
    def health_check(self) -> SourceHealth:
        """Confirm pybaseball is importable and can produce one small dataset.
        Never raises — a missing library degrades the source so the MLB model
        drops the FIP/park/splits features rather than crashing."""
        start = time.time()
        pyb = self._pyb()
        if pyb is None:
            return SourceHealth(
                self.name, False, 0.0,
                detail="pybaseball not installed — `pip install pybaseball`; "
                       "MLB FIP/park/splits features degrade until present")
        try:
            factors = self.get_park_factors()
            ms = (time.time() - start) * 1000
            if factors:
                return SourceHealth(self.name, True, ms,
                                    detail=f"park factors OK ({len(factors)} parks)",
                                    last_success_at=time.time())
            # Importable but no data yet (off-season / function drift). Still
            # report healthy: the import works and accessors degrade per-call.
            return SourceHealth(self.name, True, ms,
                                detail="pybaseball importable (no park data this "
                                       "call — accessors degrade per-call)",
                                last_success_at=time.time())
        except Exception as exc:  # noqa: BLE001 — health checks must not raise
            ms = (time.time() - start) * 1000
            return SourceHealth(self.name, False, ms, detail=str(exc)[:200])


# --------------------------------------------------------------- module helpers
def _to_float(value) -> Optional[float]:
    if value is None:
        return None
    s = str(value).strip().rstrip("%")
    if not s or s.lower() in ("-", "nan", "none", "null"):
        return None
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def _pct(value) -> Optional[float]:
    """FanGraphs reports rate stats as either '23.4%' strings or 0.234 floats;
    normalize to a 0-1 fraction."""
    f = _to_float(value)
    if f is None:
        return None
    return round(f / 100.0, 4) if f > 1.0 else round(f, 4)


def _savant_pct(value) -> Optional[float]:
    """Baseball Savant reports rate stats as whole-number percents (8.5 = 8.5%);
    normalize to a 0-1 fraction. Values already < 1.0 are treated as fractions."""
    f = _to_float(value)
    if f is None:
        return None
    return round(f / 100.0, 4) if f > 1.0 else round(f, 4)


def _jsonify_row(row: dict) -> dict:
    """Coerce numpy/pandas scalar types in a DataFrame row to native Python."""
    out = {}
    for k, v in row.items():
        item = getattr(v, "item", None)
        try:
            out[str(k)] = item() if callable(item) else v
        except Exception:  # noqa: BLE001
            out[str(k)] = v
    return out


def _find_team_row(records: list[dict], team_abbr: str) -> dict:
    """The row whose Team column matches an abbreviation (case-insensitive)."""
    if not team_abbr:
        return {}
    want = team_abbr.strip().lower()
    for r in records:
        team = str(r.get("Team") or r.get("team") or "").strip().lower()
        if team == want:
            return r
    return {}


_NAME_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}


def _norm_name(name: str) -> str:
    """A name folded for tolerant matching: accents removed (José -> jose),
    punctuation dropped (O'Neil -> oneil), lowercased, generational suffixes
    (Jr/Sr/II/III) stripped, whitespace collapsed."""
    if not name:
        return ""
    decomposed = unicodedata.normalize("NFKD", str(name))
    ascii_name = "".join(c for c in decomposed if not unicodedata.combining(c))
    cleaned = "".join(c if (c.isalnum() or c.isspace()) else " "
                      for c in ascii_name.lower())
    parts = [p for p in cleaned.split() if p and p not in _NAME_SUFFIXES]
    return " ".join(parts)


def _arsenal_norm_name(row: dict) -> str:
    """Folded name for a Statcast arsenal row, which labels players as
    ``player_name`` in 'Last, First' order — flipped to 'First Last' so it
    matches the schedule's display-name form."""
    raw = row.get("player_name") or row.get("Name") or row.get("name") or ""
    raw = str(raw)
    if "," in raw:
        last, _, first = raw.partition(",")
        raw = f"{first.strip()} {last.strip()}"
    return _norm_name(raw)


def _initial_last_key(norm_name: str) -> str:
    """'first-initial last-name' key (e.g. 'f peralta') for a normalized name,
    or '' when there aren't at least two name parts."""
    parts = norm_name.split()
    if len(parts) < 2:
        return ""
    return f"{parts[0][0]} {parts[-1]}"


def _fangraphs_row_name(row: dict) -> str:
    """Folded name from a FanGraphs leaderboard row (a single ``Name`` column)."""
    return _norm_name(str(row.get("Name") or row.get("name") or ""))


def _savant_row_name(row: dict) -> str:
    """Folded name from a Baseball Savant leaderboard row, which labels players in
    'Last, First' order — either as the combined ``last_name, first_name`` column
    or as separate ``first_name`` / ``last_name`` fields — flipped to 'First Last'
    so it matches the schedule's display-name form."""
    raw = row.get("last_name, first_name") or row.get("player_name") or ""
    if not raw and (row.get("first_name") or row.get("last_name")):
        raw = f"{row.get('first_name') or ''} {row.get('last_name') or ''}"
    raw = str(raw)
    if "," in raw:
        last, _, first = raw.partition(",")
        raw = f"{first.strip()} {last.strip()}"
    return _norm_name(raw)


def _find_row(records: list[dict], player_name: str, name_of) -> dict:
    """Best matching row for a player name, given a ``name_of(row)`` extractor.
    Tries (1) an exact normalized match (accent/punctuation/suffix-folded), then
    (2) a 'first-initial + last-name' match but ONLY when it identifies exactly
    one player, so a shortened or slightly-misspelled schedule name still resolves
    without risking a wrong match when several players share an initial+surname.
    {} on no confident match."""
    if not player_name:
        return {}
    want = _norm_name(player_name)
    if not want:
        return {}
    normalized = [(r, name_of(r)) for r in records]
    for r, name in normalized:
        if name == want:
            return r
    want_key = _initial_last_key(want)
    if want_key:
        hits = [r for r, name in normalized
                if _initial_last_key(name) == want_key]
        if len(hits) == 1:
            return hits[0]
    return {}


def _find_name_row(records: list[dict], player_name: str) -> dict:
    """Best matching FanGraphs leaderboard row for a player name."""
    return _find_row(records, player_name, _fangraphs_row_name)


def _find_savant_row(records: list[dict], player_name: str) -> dict:
    """Best matching Baseball Savant leaderboard row for a player name."""
    return _find_row(records, player_name, _savant_row_name)


def _accepts_split(pyb, fn_name: str) -> bool:
    """Whether a pybaseball function accepts a ``split`` kwarg (varies by
    version). Conservative: False when the library or function is absent."""
    if pyb is None:
        return False
    fn = getattr(pyb, fn_name, None)
    if fn is None:
        return False
    try:
        import inspect
        return "split" in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
