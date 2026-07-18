"""MLB Stats API client wrapper.

Single responsibility: provide structured access to MLB game schedules, team
records, season stats, and probable pitchers from MLB's free official Stats API
(https://statsapi.mlb.com — unauthenticated, no key required). It is a dumb pipe
with caching and health reporting; it contains NO prediction logic. The model
that starts "helping" the source is a layering bug.

The underlying HTTP layer is the well-maintained ``MLB-StatsAPI`` library
(``pip install MLB-StatsAPI``, imported as ``statsapi``) — we don't roll our own
HTTP when a maintained wrapper exists. The import is optional: if the library
isn't installed the source degrades to ``healthy=False`` and every accessor
returns an empty result, exactly like PandaScore degrades without an API key.
The MLB niche then simply can't price (the quant abstains) rather than crashing.

Rate-limit prudence: the Stats API publishes no strict limits but we treat it
with respect. Every accessor is cached locally — the schedule for a short TTL
(it changes intra-day as games go final), team/pitcher season stats for an hour
(they barely move game-to-game). Schedule is fetched once per scan cycle; team
and pitcher stats are fetched on demand and cached aggressively.

Swappability (SRP): a different provider (SportsDataIO, etc.) drops in by
replacing ONLY this file — the niche consumes the dict shapes documented on each
method, never the underlying library.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import Any, Optional

from config import cfg_get
from data_sources.base import DataSource, SourceHealth

log = logging.getLogger(__name__)

try:  # optional dependency — degrade cleanly when absent (mirrors PandaScore)
    import statsapi  # type: ignore
except Exception:  # noqa: BLE001 — ImportError or a broken transitive dep
    statsapi = None

import unicodedata as _unicodedata

_NAME_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}


def _name_variants(name: str) -> list[str]:
    """Ordered fallbacks for a player-name lookup: the original first, then an
    accent-folded form (José -> Jose), then a suffix-stripped form (Tatis Jr. ->
    Tatis). Deduped, original-first, so the cheapest exact match wins and the
    library only sees folded names when the exact one missed."""
    variants: list[str] = []

    def _add(value: str) -> None:
        value = " ".join((value or "").split())
        if value and value not in variants:
            variants.append(value)

    _add(name)
    folded = "".join(
        c for c in _unicodedata.normalize("NFKD", name or "")
        if not _unicodedata.combining(c))
    _add(folded)
    tokens = [t for t in folded.replace(".", " ").split()
              if t.lower().strip(".") not in _NAME_SUFFIXES]
    _add(" ".join(tokens))
    return variants


def _to_float(value) -> Optional[float]:
    """Parse a stat value (often a string like '4.10' or '.275') to float, or
    None when it's missing/sentinel ('-', '.---', '')."""
    if value is None:
        return None
    s = str(value).strip()
    if not s or s in ("-", ".---", "--", "null"):
        return None
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def _to_int(value) -> Optional[int]:
    f = _to_float(value)
    return int(f) if f is not None else None


def _total_bases(row: dict) -> int:
    """Total bases for a hitting game-log row. Prefer the API's ``totalBases``;
    otherwise reconstruct from the hit breakdown (1B + 2*2B + 3*3B + 4*HR)."""
    tb = _to_int(row.get("totalBases"))
    if tb is not None:
        return tb
    h = _to_int(row.get("hits")) or 0
    doubles = _to_int(row.get("doubles")) or 0
    triples = _to_int(row.get("triples")) or 0
    hr = _to_int(row.get("homeRuns")) or 0
    singles = max(0, h - doubles - triples - hr)
    return singles + 2 * doubles + 3 * triples + 4 * hr


def _innings_to_float(value) -> Optional[float]:
    """MLB reports innings pitched in thirds notation: '123.1' = 123 1/3, '.2' =
    2/3. Convert to true innings (123.333…) for rate math like FIP. None for a
    missing/sentinel value."""
    f = _to_float(value)
    if f is None:
        return None
    whole = int(f)
    third = round(f - whole, 1)
    return whole + {0.1: 1.0 / 3.0, 0.2: 2.0 / 3.0}.get(third, 0.0)


def _innings_to_outs(value) -> Optional[int]:
    """Outs recorded from innings-pitched thirds notation: '6.2' = 6 2/3 IP = 20
    outs, '.1' = 1 out. The direct boxscore ``outs`` field is preferred; this is
    the fallback that settles the pitcher-outs prop when only IP is reported."""
    f = _to_float(value)
    if f is None:
        return None
    whole = int(f)
    third = round(f - whole, 1)
    return whole * 3 + {0.1: 1, 0.2: 2}.get(third, 0)


def _compute_fip(hr, bb, hbp, k, innings, constant) -> Optional[float]:
    """Fielding Independent Pitching from its raw components:
    ``(13*HR + 3*(BB+HBP) - 2*K) / IP + league_constant``. FIP isolates a
    pitcher's skill from the defense/luck behind him and predicts short windows
    far better than ERA. None when a core component or innings is missing (we
    never guess). HBP defaults to 0 — a small, sometimes-absent term whose
    omission changes FIP negligibly."""
    if None in (hr, bb, k) or not innings:
        return None
    hbp = hbp or 0
    return round((13 * hr + 3 * (bb + hbp) - 2 * k) / innings + constant, 2)


def _game_log_rows(data: dict) -> list[dict]:
    """Flatten a ``player_stat_data`` gameLog payload into stat rows."""
    if not isinstance(data, dict):
        return []
    stats = data.get("stats")
    if isinstance(stats, list) and stats:
        splits = stats[0].get("splits") or []
        return [s.get("stat", s) for s in splits if isinstance(s, dict)]
    return []


def _parse_lineup_payload(raw: dict) -> Optional[dict]:
    """Best-effort lineup parse from ``boxscore_data`` / ``livefeed_data``."""
    if not isinstance(raw, dict):
        return None
    # livefeed nests under liveData.boxscore; boxscore_data is flat home/away.
    box = raw
    if "liveData" in raw:
        box = (raw.get("liveData") or {}).get("boxscore") or raw
    home = _team_lineup_side(box.get("home") or box.get("teams", {}).get("home"))
    away = _team_lineup_side(box.get("away") or box.get("teams", {}).get("away"))
    if not home.get("batting_order") and not away.get("batting_order"):
        return None
    confirmed = bool(home.get("batting_order") or away.get("batting_order"))
    return {"confirmed": confirmed, "home": home, "away": away}


def _team_lineup_side(side: dict) -> dict:
    """Extract batting order + probable starter id from one side blob."""
    if not isinstance(side, dict):
        return {"batting_order": [], "pitcher_id": None}
    players = side.get("players") or {}
    batters = side.get("batters") or side.get("battingOrder") or []
    order: list[dict] = []
    for idx, bid in enumerate(batters):
        try:
            pid = int(bid)
        except (TypeError, ValueError):
            continue
        entry = players.get(f"ID{pid}") or players.get(str(pid)) or {}
        person = entry.get("person") or entry
        pos = (entry.get("position") or {}).get("abbreviation")
        # Pitchers are never batters under the universal DH; a pregame boxscore
        # 'batters' list can still include the starter and relievers, so drop them
        # here — otherwise the batter prop models are handed non-hitters and abstain
        # noisily ('no HR rate for <pitcher>') on players who never come to bat.
        if pos == "P":
            continue
        order.append({
            "player_id": pid,
            "name": person.get("fullName") or person.get("name"),
            "order": idx + 1,
            "position": pos,
            "bats": (person.get("batSide") or {}).get("code")
            if isinstance(person.get("batSide"), dict)
            else person.get("batSide"),
        })
    pitchers = side.get("pitchers") or []
    pitcher_id = None
    if pitchers:
        try:
            pitcher_id = int(pitchers[0])
        except (TypeError, ValueError):
            pitcher_id = None
    return {"batting_order": order, "pitcher_id": pitcher_id}


def _parse_player_box(raw: dict, player_id: int) -> Optional[dict]:
    """One player's batting + pitching line from a box score, found on either
    side. Computes total bases from the hit breakdown when the feed omits it.
    None when the player isn't in the box score."""
    if not isinstance(raw, dict) or not player_id:
        return None
    # livefeed nests under liveData.boxscore; boxscore_data is flat home/away.
    box = (raw.get("liveData") or {}).get("boxscore") or raw \
        if "liveData" in raw else raw
    key = f"ID{int(player_id)}"
    for side_name in ("home", "away"):
        side = box.get(side_name) or box.get("teams", {}).get(side_name) or {}
        player = (side.get("players") or {}).get(key)
        if not player:
            continue
        stats = player.get("stats") or {}
        bat = stats.get("batting") or {}
        pit = stats.get("pitching") or {}
        return {"batting": _batting_line(bat),
                "pitching": {
                    "strikeOuts": _to_int(pit.get("strikeOuts")),
                    # Outs recorded settles the pitcher-outs prop; prefer the
                    # direct field, fall back to innings-pitched thirds.
                    "outs": (_to_int(pit.get("outs"))
                             if pit.get("outs") is not None
                             else _innings_to_outs(pit.get("inningsPitched"))),
                }}
    return None


def _batting_line(bat: dict) -> dict:
    """The settled batting stats, with total bases computed from the hit
    breakdown (1B+2·2B+3·3B+4·HR) when the feed doesn't report it directly."""
    hr = _to_int(bat.get("homeRuns"))
    hits = _to_int(bat.get("hits"))
    tb = _to_int(bat.get("totalBases"))
    if tb is None and hits is not None:
        doubles = _to_int(bat.get("doubles")) or 0
        triples = _to_int(bat.get("triples")) or 0
        # hits already counts each XBH once; add the extra bases beyond the first.
        tb = hits + doubles + 2 * triples + 3 * (hr or 0)
    return {"homeRuns": hr, "hits": hits, "totalBases": tb,
            "rbi": _to_int(bat.get("rbi")), "runs": _to_int(bat.get("runs")),
            "stolenBases": _to_int(bat.get("stolenBases")),
            "baseOnBalls": _to_int(bat.get("baseOnBalls")),
            "strikeOuts": _to_int(bat.get("strikeOuts"))}


def _parse_live_state(raw: dict, game_pk: int) -> Optional[dict]:
    """Extract live in-game state from a full game-feed payload, or None.

    Tolerant of the feed's nested shape (``gameData.status`` +
    ``liveData.linescore`` + ``liveData.boxscore``). Returns the compact dict the
    niche's re-price layer fingerprints."""
    if not isinstance(raw, dict):
        return None
    game_data = raw.get("gameData") or {}
    live_data = raw.get("liveData") or {}
    status = game_data.get("status") or {}
    abstract = str(status.get("abstractGameState") or "").lower()
    detailed = status.get("detailedState") or status.get("abstractGameState")
    linescore = live_data.get("linescore") or {}
    teams = linescore.get("teams") or {}
    defense = linescore.get("defense") or {}
    pitcher = defense.get("pitcher") or {}
    current_pitcher_id = pitcher.get("id")
    pitch_count = _current_pitcher_pitches(live_data, current_pitcher_id)
    is_live = abstract == "live"
    return {
        "game_pk": game_pk,
        "status": detailed,
        "abstract_state": abstract,
        "inning": _to_int(linescore.get("currentInning")),
        "inning_state": linescore.get("inningState"),
        "outs": _to_int(linescore.get("outs")),
        "home_score": _to_int((teams.get("home") or {}).get("runs")),
        "away_score": _to_int((teams.get("away") or {}).get("runs")),
        "current_pitcher_id": _to_int(current_pitcher_id),
        "current_pitcher_pitches": pitch_count,
        "is_live": is_live,
    }


def _current_pitcher_pitches(live_data: dict, pitcher_id) -> Optional[int]:
    """The active pitcher's pitch count from the boxscore pitching line, or None."""
    if not pitcher_id:
        return None
    box = live_data.get("boxscore") or {}
    teams = box.get("teams") or {}
    for side in ("home", "away"):
        players = (teams.get(side) or {}).get("players") or {}
        entry = players.get(f"ID{pitcher_id}") or players.get(str(pitcher_id))
        if not isinstance(entry, dict):
            continue
        pitching = (entry.get("stats") or {}).get("pitching") or {}
        pitches = pitching.get("numberOfPitches") or pitching.get("pitchesThrown")
        val = _to_int(pitches)
        if val is not None:
            return val
    return None


class MLBStatsAPISource(DataSource):
    """The MLB Stats API as an onus4 data source."""

    name = "mlb_stats_api"
    description = (
        "MLB Stats API (free, official, no key). Query: {kind:'schedule', "
        "date:'YYYY-MM-DD'} or {kind:'schedule', start_date, end_date} for the "
        "game schedule with probable pitchers; the wrapper also exposes "
        "get_team_season_stats(team_id), get_pitcher_season_stats(player_id), "
        "and get_head_to_head(a,b) for the quant model."
    )
    # The Stats API is forgiving but unmetered politeness is the rule.
    min_request_interval = 0.5
    cache_ttl = 300.0   # schedule TTL (intra-day games go final)

    def __init__(self, memory=None, config=None) -> None:
        super().__init__()
        self.memory = memory
        self.config = config
        # Season/per-entity stats barely move game-to-game — cache for an hour.
        self._stats_ttl = cfg_get(config, "mlb_team_stats_refresh_seconds", 3600)
        self._schedule_ttl = cfg_get(config, "mlb_stats_api_cache_seconds", 300)
        # League FIP constant (~3.10-3.20, drifts slightly year to year). Used to
        # scale computed FIP onto the ERA scale; overridable per season via config.
        self._fip_constant = cfg_get(config, "mlb_fip_constant", 3.10)
        # A second cache, keyed by accessor+args, for the dict-returning methods
        # (the base-class cache only covers the list[dict] get() path).
        self._memo: dict[tuple, tuple[float, Any]] = {}

    @property
    def available(self) -> bool:
        return statsapi is not None

    # ------------------------------------------------------- DataSource ABC
    def fetch(self, query: dict) -> Any:
        """Raw schedule fetch (the only get()-path query). Returns an explicit
        empty marker when the library is unavailable so normalize() yields []
        and the niche degrades rather than crashing."""
        if statsapi is None:
            return {"backend": "nolib", "data": []}
        kind = query.get("kind", "schedule")
        if kind != "schedule":
            return {"backend": "unsupported", "data": []}
        params: dict = {}
        if query.get("date"):
            params["date"] = query["date"]
        if query.get("start_date"):
            params["start_date"] = query["start_date"]
        if query.get("end_date"):
            params["end_date"] = query["end_date"]
        if not params:
            params["date"] = datetime.now().strftime("%Y-%m-%d")
        return {"backend": "api", "data": statsapi.schedule(**params)}

    def normalize(self, raw: Any) -> list[dict]:
        if not isinstance(raw, dict) or raw.get("backend") != "api":
            return []
        now = time.time()
        out: list[dict] = []
        for g in raw.get("data", []) or []:
            out.append(self._normalize_game(g, now))
        return out

    @staticmethod
    def _normalize_game(g: dict, now: float) -> dict:
        return {
            "source": "mlb_stats_api",
            "record_type": "game",
            "game_id": g.get("game_id"),
            "game_date": g.get("game_date"),
            "game_datetime": g.get("game_datetime"),
            "status": g.get("status"),
            "home_team": g.get("home_name"),
            "away_team": g.get("away_name"),
            "home_id": g.get("home_id"),
            "away_id": g.get("away_id"),
            "home_score": g.get("home_score"),
            "away_score": g.get("away_score"),
            "probable_pitcher_home": g.get("home_probable_pitcher"),
            "probable_pitcher_away": g.get("away_probable_pitcher"),
            "probable_pitcher_home_id": g.get("home_probable_pitcher_id"),
            "probable_pitcher_away_id": g.get("away_probable_pitcher_id"),
            "venue": g.get("venue_name"),
            # Doubleheader disambiguation: game_num is 1 or 2 on a split/double
            # header day (else 1), doubleheader is 'N'/'S'/'Y'. Carried through so
            # game_disambiguation can pick the RIGHT game of a same-teams DH.
            "game_num": g.get("game_num"),
            "doubleheader": g.get("doubleheader"),
            "fetched_at": now,
        }

    def health_check(self) -> SourceHealth:
        """Probe that we can reach the Stats API and parse a response.

        Deliberately does NOT probe today's schedule: an empty schedule is a
        rare but perfectly valid in-season state (All-Star break, scheduled
        off-days), and the old schedule probe also degraded the whole source
        whenever ``statsapi.schedule`` raised transiently. Instead we look up a
        fixed, permanent team (the Yankees) — a tiny, reliable call that
        exercises the exact library path the models use. Never raises: a missing
        library or unreachable API degrades the source (healthy=False) so the
        MLB niche abstains rather than crashing."""
        if statsapi is None:
            return SourceHealth(
                self.name, False, 0.0,
                detail="MLB-StatsAPI library not installed — `pip install "
                       "MLB-StatsAPI`; MLB niche abstains until present")
        start = time.time()
        try:
            teams = statsapi.lookup_team("New York Yankees")
            ms = (time.time() - start) * 1000
            if not teams:
                return SourceHealth(
                    self.name, False, ms,
                    detail="Yankees lookup returned empty — Stats API reachable "
                           "but returning no data (possible API change)")
            return SourceHealth(
                self.name, True, ms,
                detail=f"team lookup OK (NYY id={teams[0].get('id')})",
                last_success_at=time.time())
        except Exception as exc:  # noqa: BLE001 — health checks must not raise
            ms = (time.time() - start) * 1000
            return SourceHealth(self.name, False, ms, detail=str(exc)[:200])

    def health_query(self) -> dict:
        return {"kind": "schedule"}

    # ------------------------------------------------------- memo helper
    def _cached(self, key: tuple, producer, ttl: float):
        """Memoize a dict-returning accessor for ``ttl`` seconds. Keeps per-team
        and per-pitcher stats from being re-fetched every market we score."""
        now = time.time()
        hit = self._memo.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
        value = producer()
        self._memo[key] = (now, value)
        return value

    @staticmethod
    def _current_season() -> int:
        return datetime.now().year

    # ------------------------------------------------------- public accessors
    def get_schedule(self, start_date: str, end_date: str | None = None
                     ) -> list[dict]:
        """Games in the date window (inclusive). Each dict carries game_id,
        game_date, home/away team + id, status, probable pitchers (+ ids), and
        venue. Cached for the schedule TTL via the base get() path."""
        query = {"kind": "schedule"}
        if end_date:
            query["start_date"] = start_date
            query["end_date"] = end_date
        else:
            query["date"] = start_date
        return self.get(query)

    def cache_ttl_for(self, query: dict) -> float:
        return self._schedule_ttl

    def get_all_teams(self) -> list[dict]:
        """All 30 MLB teams as ``{team_id, name, abbreviation}`` — the bootstrap
        pre-fetch. Cached for the stats TTL (the team list never changes mid-
        season)."""
        def _produce() -> list[dict]:
            if statsapi is None:
                return []
            try:
                resp = statsapi.get("teams", {"sportId": 1})
            except Exception as exc:  # noqa: BLE001
                log.info("mlb: get_all_teams failed: %s", exc)
                return []
            out = []
            for t in (resp or {}).get("teams", []) or []:
                out.append({"team_id": t.get("id"), "name": t.get("name"),
                            "abbreviation": t.get("abbreviation")})
            return out
        return self._cached(("all_teams",), _produce, self._stats_ttl)

    def get_team(self, team_id: int) -> Optional[dict]:
        """Team metadata for one id, or None."""
        for t in self.get_all_teams():
            if t.get("team_id") == team_id:
                return t
        return None

    def get_team_by_name(self, name: str) -> Optional[dict]:
        """Resolve a team name/abbreviation to a team record via the library's
        lookup_team. None when nothing matches."""
        if statsapi is None or not name:
            return None
        def _produce():
            try:
                matches = statsapi.lookup_team(name)
            except Exception as exc:  # noqa: BLE001
                log.info("mlb: lookup_team(%r) failed: %s", name, exc)
                return None
            if not matches:
                return None
            t = matches[0]
            return {"team_id": t.get("id"), "name": t.get("name"),
                    "abbreviation": t.get("teamCode") or t.get("abbreviation")}
        return self._cached(("team_by_name", name.lower()), _produce,
                            self._stats_ttl)

    def get_player_id(self, name: str) -> Optional[int]:
        """Resolve a player's display name to their MLB Stats API player id via
        the library's ``lookup_player``. None when nothing matches or the call
        fails. This is the crosswalk that unlocks the reliable, id-keyed
        component-FIP path when the schedule named a probable starter but didn't
        stamp the id (common before official lineups post). Cached by name."""
        if statsapi is None or not name:
            return None

        def _produce():
            # Try the name as given, then progressively folded variants. The
            # schedule names starters with accents (José) and suffixes (Jr.) that
            # the library's exact lookup misses — the root cause of pitchers
            # resolving to entity_not_found. Each variant is a cheap library call;
            # the first that resolves wins.
            for variant in _name_variants(name):
                try:
                    matches = statsapi.lookup_player(variant)
                except Exception as exc:  # noqa: BLE001
                    log.info("mlb: lookup_player(%r) failed: %s", variant, exc)
                    continue
                if matches:
                    pid = matches[0].get("id")
                    if pid is not None:
                        return int(pid)
            return None

        return self._cached(("player_id", name.lower()), _produce,
                            self._stats_ttl)

    def get_team_season_stats(self, team_id: int, season: int | None = None
                              ) -> dict:
        """Season-to-date team stats: runs_scored, runs_allowed, wins, losses,
        win_pct, games_played, ops, era, bat_k_pct (team strikeout rate per PA),
        recent_form_last_10, home_record, away_record. Missing values are None —
        the model treats them as absent features (honest low confidence) rather
        than fabricating numbers."""
        season = season or self._current_season()

        def _produce() -> dict:
            hitting = self._team_stat_split(team_id, season, "hitting")
            pitching = self._team_stat_split(team_id, season, "pitching")
            record = self._team_record(team_id, season)
            wins = _to_int(record.get("wins"))
            losses = _to_int(record.get("losses"))
            gp = (wins or 0) + (losses or 0)
            # How often this lineup strikes out (team K per plate appearance).
            # The single most predictive opponent input for a pitcher-strikeout
            # prop: a high-K offense lifts a starter's expected punchouts. None
            # when the hitting split lacks strikeouts/PA.
            team_k = _to_int(hitting.get("strikeOuts"))
            team_pa = _to_int(hitting.get("plateAppearances"))
            bat_k_pct = (team_k / team_pa) if (team_k is not None and team_pa) \
                else None
            return {
                "team_id": team_id,
                "season": season,
                "runs_scored": _to_float(hitting.get("runs")),
                "runs_allowed": _to_float(pitching.get("runs")),
                "wins": wins,
                "losses": losses,
                "win_pct": (wins / gp) if gp else None,
                "games_played": gp,
                "ops": _to_float(hitting.get("ops")),
                "era": _to_float(pitching.get("era")),
                "team_fip": None,   # not exposed by the Stats API; AI may refine
                "bat_k_pct": round(bat_k_pct, 4) if bat_k_pct is not None
                else None,
                "recent_form_last_10": record.get("last_ten"),
                "home_record": record.get("home"),
                "away_record": record.get("away"),
            }

        return self._cached(("team_stats", team_id, season), _produce,
                            self._stats_ttl)

    def get_pitcher_season_stats(self, player_id: int, season: int | None = None
                                 ) -> Optional[dict]:
        """A starter's season stats: ERA, WHIP, FIP, IP, K, K9, BB, HR, HR9,
        games_started, recent_starts_last_5. None when no player id is given (no
        probable pitcher announced) or the lookup fails — the model then simply
        skips the pitcher adjustment. K9 (strikeouts per 9 IP) and games_started
        feed the pitcher-strikeout prop model; HR9 feeds the home-run prop."""
        if not player_id or statsapi is None:
            return None
        season = season or self._current_season()

        def _produce() -> Optional[dict]:
            try:
                data = statsapi.player_stat_data(
                    player_id, group="pitching", type="season")
            except Exception as exc:  # noqa: BLE001
                log.info("mlb: pitcher %s stat fetch failed: %s",
                         player_id, exc)
                return None
            stats = self._first_stat_block(data)
            if not stats:
                return None
            # MLB doesn't publish FIP, but it exposes the raw components — so we
            # compute it here (official source, keyed by player_id) instead of
            # scraping FanGraphs. Falls back to None when components are missing.
            innings = _innings_to_float(stats.get("inningsPitched"))
            hr = _to_int(stats.get("homeRuns"))
            fip = _compute_fip(
                hr,
                _to_int(stats.get("baseOnBalls")),
                _to_int(stats.get("hitByPitch")),
                _to_int(stats.get("strikeOuts")),
                innings, self._fip_constant)
            # HR allowed per 9 IP — the matchup signal the player home-run model
            # uses to nudge a hitter's HR rate for a homer-prone/-stingy starter.
            hr9 = round(hr * 9.0 / innings, 3) if (hr is not None and innings) \
                else None
            strikeouts = _to_int(stats.get("strikeOuts"))
            # Strikeouts per 9 IP — the core rate the pitcher-strikeout prop model
            # turns into an expected-K Poisson mean. None when innings are missing.
            k9 = round(strikeouts * 9.0 / innings, 3) \
                if (strikeouts is not None and innings) else None
            # Walks per 9 IP — the opposing-starter command signal the batter
            # walks model lifts/shrinks a hitter's BB rate with.
            walks = _to_int(stats.get("baseOnBalls"))
            bb9 = round(walks * 9.0 / innings, 3) \
                if (walks is not None and innings) else None
            # Games started — lets the strikeout model estimate IP-per-start
            # (workload) instead of assuming a flat league default. Total
            # appearances ride along so the workload read can detect a mixed
            # relief/start season (IP÷GS is contaminated for those).
            games_started = _to_int(stats.get("gamesStarted"))
            games_pitched = _to_int(stats.get("gamesPitched")
                                    or stats.get("gamesPlayed"))
            return {
                "player_id": player_id,
                "season": season,
                "ERA": _to_float(stats.get("era")),
                "WHIP": _to_float(stats.get("whip")),
                "FIP": fip,
                "IP": _to_float(stats.get("inningsPitched")),
                "K": strikeouts,
                "K9": k9,
                "BB": walks,
                "BB9": bb9,
                "HR": hr,
                "HR9": hr9,
                "games_started": games_started,
                "games_pitched": games_pitched,
                "recent_starts_last_5": None,
            }

        return self._cached(("pitcher_stats", player_id, season), _produce,
                            self._stats_ttl)

    def get_batter_season_stats(self, player_id: int, season: int | None = None
                                ) -> Optional[dict]:
        """A hitter's season stats: HR, H, AB, PA, AVG, OBP, SLG. None when no
        player id is given or the lookup fails — the player-prop models then
        abstain rather than guess. The Phase 2 complement to
        ``get_pitcher_season_stats``: HR and PA feed the home-run model's per-PA
        rate; H and PA feed the hits over/under model."""
        if not player_id or statsapi is None:
            return None
        season = season or self._current_season()

        def _produce() -> Optional[dict]:
            try:
                data = statsapi.player_stat_data(
                    player_id, group="hitting", type="season")
            except Exception as exc:  # noqa: BLE001
                log.info("mlb: batter %s stat fetch failed: %s", player_id, exc)
                return None
            stats = self._first_stat_block(data)
            if not stats:
                return None
            pa = _to_int(stats.get("plateAppearances"))
            ab = _to_int(stats.get("atBats"))
            return {
                "player_id": player_id,
                "season": season,
                "HR": _to_int(stats.get("homeRuns")),
                "H": _to_int(stats.get("hits")),
                "AB": ab,
                "PA": pa,
                # Strikeouts and walks let a matchup blend a hitter's contact
                # tendency against a pitcher's K profile (strikeout props) and
                # keep AVG/OBP/SLG honest. None when the line is missing.
                "SO": _to_int(stats.get("strikeOuts")),
                "BB": _to_int(stats.get("baseOnBalls")),
                "AVG": _to_float(stats.get("avg")),
                "OBP": _to_float(stats.get("obp")),
                "SLG": _to_float(stats.get("slg")),
                "TB": _to_int(stats.get("totalBases")),
                # Runs and RBIs feed the total-bases and hits+runs+RBIs prop
                # models (KXMLBTB / KXMLBHRR). None when the line is missing.
                "R": _to_int(stats.get("runs")),
                "RBI": _to_int(stats.get("rbi")),
                # Stolen bases + games feed the stolen-base prop's per-game rate;
                # caught-stealing rounds out the attempt/success picture the
                # SB enrichment folds in (a 90% success burner ≠ a coin-flip
                # runner with the same SB count).
                "SB": _to_int(stats.get("stolenBases")),
                "CS": _to_int(stats.get("caughtStealing")),
                "SB_pct": _to_float(stats.get("stolenBasePercentage")),
                "G": _to_int(stats.get("gamesPlayed")),
            }

        return self._cached(("batter_stats", player_id, season), _produce,
                            self._stats_ttl)

    def get_batter_vs_pitcher(self, batter_id: int,
                              pitcher_id: int) -> Optional[dict]:
        """A batter's CAREER line against one specific pitcher, at the
        plate-appearance level: ``{PA, BB, SO, H, AB}``. None when either id is
        missing or the pair has never met. This is the dense pair signal the
        walks model reads (how often THIS pitcher walks THIS batter), far
        cheaper than pitch-level Statcast logs — one hydrated people call,
        cached long (a career pair record moves slowly)."""
        if not batter_id or not pitcher_id or statsapi is None:
            return None

        def _produce() -> Optional[dict]:
            try:
                resp = statsapi.get("people", {
                    "personIds": int(batter_id),
                    "hydrate": (f"stats(group=[hitting],type=[vsPlayerTotal],"
                                f"opposingPlayerId={int(pitcher_id)})")})
            except Exception as exc:  # noqa: BLE001
                log.info("mlb: vsPlayer %s vs %s failed: %s",
                         batter_id, pitcher_id, exc)
                return None
            for person in (resp or {}).get("people") or []:
                for block in person.get("stats") or []:
                    for sp in block.get("splits") or []:
                        st = sp.get("stat") or {}
                        if not st:
                            continue
                        return {
                            "batter_id": int(batter_id),
                            "pitcher_id": int(pitcher_id),
                            "PA": _to_int(st.get("plateAppearances")),
                            "BB": _to_int(st.get("baseOnBalls")),
                            "SO": _to_int(st.get("strikeOuts")),
                            "H": _to_int(st.get("hits")),
                            "AB": _to_int(st.get("atBats")),
                        }
            return None

        ttl = cfg_get(self.config, "mlb_vs_pitcher_cache_seconds", 86400)
        return self._cached(("vs_pitcher", int(batter_id), int(pitcher_id)),
                            _produce, ttl)

    def get_catcher_caught_stealing(self, player_id: int,
                                    season: int | None = None
                                    ) -> Optional[dict]:
        """A catcher's season caught-stealing record: ``{CS, SB_allowed,
        cs_pct}`` (cs_pct = CS / attempts against). None when no id is given or
        the lookup fails — the stolen-base enrichment then skips the catcher
        factor. Dumb pipe: no baseball logic, just the season catching line."""
        if not player_id or statsapi is None:
            return None
        season = season or self._current_season()

        def _produce() -> Optional[dict]:
            try:
                data = statsapi.player_stat_data(
                    player_id, group="catching", type="season")
            except Exception as exc:  # noqa: BLE001
                log.info("mlb: catcher %s stat fetch failed: %s",
                         player_id, exc)
                return None
            stats = self._first_stat_block(data)
            if not stats:
                return None
            cs = _to_int(stats.get("caughtStealing"))
            sb = _to_int(stats.get("stolenBases"))    # allowed, in this group
            attempts = (cs or 0) + (sb or 0)
            return {
                "player_id": player_id,
                "season": season,
                "CS": cs,
                "SB_allowed": sb,
                "cs_pct": round((cs or 0) / attempts, 4) if attempts else None,
            }

        return self._cached(("catcher_stats", player_id, season), _produce,
                            self._stats_ttl)

    def get_batter_split_vs_hand(self, player_id: int, hand: str,
                                 season: int | None = None) -> dict:
        """A hitter's season split vs LHP or RHP: ``{hand, pa, avg, obp, slg,
        ops}`` or ``{}``. ``hand`` is the PITCHER's throwing hand ('L'/'R'); the
        platoon model compares this to the hitter's overall line for a player-
        specific edge instead of a generic L/R table. {} degrades cleanly."""
        if not player_id or statsapi is None or not hand:
            return {}
        code = "vl" if str(hand).strip().upper().startswith("L") else "vr"
        season = season or self._current_season()

        def _produce() -> dict:
            try:
                resp = statsapi.get("people", {
                    "personIds": int(player_id),
                    "hydrate": (f"stats(group=[hitting],type=[statSplits],"
                                f"sitCodes=[{code}],season={season})")})
            except Exception as exc:  # noqa: BLE001
                log.info("mlb: batter split %s vs %s failed: %s",
                         player_id, code, exc)
                return {}
            for person in (resp or {}).get("people") or []:
                for block in person.get("stats") or []:
                    for sp in block.get("splits") or []:
                        st = sp.get("stat") or {}
                        if not st:
                            continue
                        return {
                            "hand": code,
                            "pa": _to_int(st.get("plateAppearances")),
                            "avg": _to_float(st.get("avg")),
                            "obp": _to_float(st.get("obp")),
                            "slg": _to_float(st.get("slg")),
                            "ops": _to_float(st.get("ops")),
                        }
            return {}

        return self._cached(("batter_split", player_id, code, season),
                            _produce, self._stats_ttl) or {}

    def get_head_to_head(self, team_a_id: int, team_b_id: int,
                         season: int | None = None) -> dict:
        """This season's head-to-head between two teams: ``{games, a_wins,
        b_wins, recent}`` derived from the schedule. Empty counts when the API is
        unavailable — the model falls back to season-level strength only."""
        season = season or self._current_season()

        def _produce() -> dict:
            if statsapi is None:
                return {"games": 0, "a_wins": 0, "b_wins": 0, "recent": []}
            try:
                sched = statsapi.schedule(
                    start_date=f"{season}-03-01", end_date=f"{season}-12-01",
                    team=team_a_id, opponent=team_b_id)
            except Exception as exc:  # noqa: BLE001
                log.info("mlb: head_to_head(%s,%s) failed: %s",
                         team_a_id, team_b_id, exc)
                return {"games": 0, "a_wins": 0, "b_wins": 0, "recent": []}
            a_wins = b_wins = games = 0
            recent: list[dict] = []
            for g in sched or []:
                if str(g.get("status", "")).lower() != "final":
                    continue
                games += 1
                winning_id = g.get("winning_team")
                home_id, away_id = g.get("home_id"), g.get("away_id")
                home_score = _to_int(g.get("home_score"))
                away_score = _to_int(g.get("away_score"))
                winner_id = None
                if home_score is not None and away_score is not None:
                    winner_id = home_id if home_score > away_score else away_id
                if winner_id == team_a_id:
                    a_wins += 1
                elif winner_id == team_b_id:
                    b_wins += 1
                recent.append({"game_date": g.get("game_date"),
                               "winner": winning_id})
            return {"games": games, "a_wins": a_wins, "b_wins": b_wins,
                    "recent": recent[-5:]}

        return self._cached(("h2h", team_a_id, team_b_id, season), _produce,
                            self._stats_ttl)

    def get_player_profile(self, player_id: int) -> Optional[dict]:
        """Bio fields the prop models need for platoon math: ``bats`` (L/R/S),
        ``throws`` (L/R), ``full_name``. None when unavailable."""
        if not player_id or statsapi is None:
            return None

        def _produce() -> Optional[dict]:
            try:
                resp = statsapi.get("people", {"personIds": player_id})
            except Exception as exc:  # noqa: BLE001
                log.info("mlb: player profile %s failed: %s", player_id, exc)
                return None
            people = (resp or {}).get("people") or []
            if not people:
                return None
            p = people[0]
            bat = (p.get("batSide") or {}).get("code")
            throw = (p.get("pitchHand") or {}).get("code")
            return {
                "player_id": player_id,
                "full_name": p.get("fullName") or p.get("firstName"),
                "bats": bat,
                "throws": throw,
            }

        return self._cached(("player_profile", player_id), _produce,
                            self._stats_ttl)

    def get_game_lineup(self, game_pk: int) -> Optional[dict]:
        """Confirmed (or best-available) lineups for a game.

        Returns ``{confirmed, home: {batting_order, pitcher_id}, away: {...}}``
        where each batting_order entry is ``{player_id, name, order, bats}``.
        ``confirmed`` is True when a non-empty batting order was parsed (the
        official feed posted lineups). Cached briefly — lineups move near first
        pitch."""
        if not game_pk or statsapi is None:
            return None
        ttl = cfg_get(self.config, "mlb_lineup_cache_seconds", 120)

        def _produce() -> Optional[dict]:
            raw = None
            for fn_name in ("boxscore_data", "livefeed_data"):
                fn = getattr(statsapi, fn_name, None)
                if not callable(fn):
                    continue
                try:
                    raw = fn(int(game_pk))
                except Exception as exc:  # noqa: BLE001
                    log.info("mlb: %s(%s) failed: %s", fn_name, game_pk, exc)
                    raw = None
                if raw:
                    break
            if not raw:
                return None
            parsed = _parse_lineup_payload(raw)
            if parsed is None:
                return None
            parsed["game_pk"] = int(game_pk)
            return parsed

        return self._cached(("lineup", int(game_pk)), _produce, ttl)

    def get_player_game_stats(self, game_pk: int, player_id: int
                              ) -> Optional[dict]:
        """One player's ACTUAL line in a (final) game: ``{"batting": {homeRuns,
        hits, totalBases, rbi, runs, strikeOuts}, "pitching": {strikeOuts}}``.
        None when the game/player isn't in the box score. This is what settles a
        delivered thesis against reality. Cached long — a final box score is
        immutable."""
        if not game_pk or not player_id or statsapi is None:
            return None
        ttl = cfg_get(self.config, "mlb_boxscore_cache_seconds", 1800)

        def _produce() -> Optional[dict]:
            try:
                raw = statsapi.boxscore_data(int(game_pk))
            except Exception as exc:  # noqa: BLE001
                log.info("mlb: boxscore_data(%s) failed: %s", game_pk, exc)
                return None
            return _parse_player_box(raw, int(player_id))

        return self._cached(("player_box", int(game_pk), int(player_id)),
                            _produce, ttl)

    def get_game_live_state(self, game_pk: int) -> Optional[dict]:
        """Live in-game state for a game, or None when it isn't live / available.

        Returns ``{status, abstract_state, inning, inning_state, outs,
        home_score, away_score, current_pitcher_id, current_pitcher_pitches,
        is_live}`` parsed from the official live feed. A dumb pipe — no
        prediction logic. Cached very briefly (live state moves pitch to pitch);
        the niche's live_state layer turns this into a re-price fingerprint."""
        if not game_pk or statsapi is None:
            return None
        ttl = cfg_get(self.config, "mlb_live_state_cache_seconds", 45)

        def _produce() -> Optional[dict]:
            try:
                raw = statsapi.get("game", {"gamePk": int(game_pk)})
            except Exception as exc:  # noqa: BLE001
                log.info("mlb: live feed %s failed: %s", game_pk, exc)
                return None
            return _parse_live_state(raw, int(game_pk))

        return self._cached(("live_state", int(game_pk)), _produce, ttl)

    def get_game_officials(self, game_pk: int) -> list[dict]:
        """Home-plate and base umpires when the game feed exposes them.
        Each row: ``{official_type, full_name}`` (type often ``Home Plate``)."""
        if not game_pk or statsapi is None:
            return []
        ttl = cfg_get(self.config, "mlb_lineup_cache_seconds", 120)

        def _produce() -> list[dict]:
            try:
                resp = statsapi.get("game", {"gamePk": int(game_pk)})
            except Exception as exc:  # noqa: BLE001
                log.info("mlb: game officials %s failed: %s", game_pk, exc)
                return []
            officials = ((resp or {}).get("gameData") or {}).get("officials") or []
            out: list[dict] = []
            for o in officials:
                if not isinstance(o, dict):
                    continue
                out.append({
                    "official_type": o.get("officialType") or o.get("type"),
                    "full_name": o.get("official", {}).get("fullName")
                    if isinstance(o.get("official"), dict)
                    else o.get("fullName"),
                })
            return out

        return self._cached(("officials", int(game_pk)), _produce, ttl) or []

    def get_pitcher_recent_starts(self, player_id: int, limit: int = 5,
                                  season: int | None = None) -> list[dict]:
        """Last ``limit`` started games: ``{date, ip, strikeouts, pitches,
        game_pk, is_start}``. Powers workload / expected-IP projection."""
        if not player_id or statsapi is None:
            return []
        season = season or self._current_season()
        lim = max(1, min(int(limit), 15))

        def _produce() -> list[dict]:
            try:
                data = statsapi.player_stat_data(
                    int(player_id), group="pitching", type="gameLog")
            except Exception as exc:  # noqa: BLE001
                log.info("mlb: pitcher gameLog %s failed: %s", player_id, exc)
                return []
            rows = _game_log_rows(data)
            starts: list[dict] = []
            for row in reversed(rows):
                gs = _to_int(row.get("gamesStarted") or row.get("gamesStarted"))
                ip = _innings_to_float(row.get("inningsPitched"))
                if ip is None or ip <= 0:
                    continue
                starts.append({
                    "date": row.get("date") or row.get("gameDate"),
                    "ip": ip,
                    "strikeouts": _to_int(row.get("strikeOuts")),
                    "pitches": _to_int(row.get("numberOfPitches")
                                       or row.get("pitchesThrown")),
                    "game_pk": _to_int(row.get("gamePk") or row.get("gameId")),
                    "is_start": bool(gs) if gs is not None else ip >= 3.0,
                })
                if len(starts) >= lim:
                    break
            return list(reversed(starts))

        return self._cached(("pitcher_starts", player_id, season, lim),
                            _produce, self._stats_ttl) or []

    def get_batter_recent_games(self, player_id: int, limit: int = 15,
                                season: int | None = None) -> list[dict]:
        """Recent hitting game-log rows for rolling-form windows:
        ``{date, pa, hr, h, ab, tb, bb, so}``. Total bases is taken straight from
        the API row when present, else reconstructed from the extra-base hits in
        the same row — so recent power (not just hit rate) is available to the
        total-bases model at no extra fetch."""
        if not player_id or statsapi is None:
            return []
        season = season or self._current_season()
        lim = max(1, min(int(limit), 30))

        def _produce() -> list[dict]:
            try:
                data = statsapi.player_stat_data(
                    int(player_id), group="hitting", type="gameLog")
            except Exception as exc:  # noqa: BLE001
                log.info("mlb: batter gameLog %s failed: %s", player_id, exc)
                return []
            rows = _game_log_rows(data)
            recent: list[dict] = []
            for row in reversed(rows):
                pa = _to_int(row.get("plateAppearances"))
                if not pa:
                    continue
                recent.append({
                    "date": row.get("date") or row.get("gameDate"),
                    "pa": pa,
                    "hr": _to_int(row.get("homeRuns")) or 0,
                    "h": _to_int(row.get("hits")) or 0,
                    "ab": _to_int(row.get("atBats")) or 0,
                    "tb": _total_bases(row),
                    "bb": _to_int(row.get("baseOnBalls")) or 0,
                    "so": _to_int(row.get("strikeOuts")) or 0,
                })
                if len(recent) >= lim:
                    break
            return list(reversed(recent))

        return self._cached(("batter_games", player_id, season, lim),
                            _produce, self._stats_ttl) or []

    # ------------------------------------------------------- internals
    def _team_stat_split(self, team_id: int, season: int, group: str) -> dict:
        """The flat ``stat`` dict for one stat group (hitting|pitching) of a team
        season, or {} when unavailable.

        Uses the Stats API ``team_stats`` endpoint. The previous ``teams`` +
        ``hydrate=stats(...)`` approach silently ignored the ``teamIds`` filter
        (it returned all 30 teams) and never populated the per-team ``stats``
        blocks — every call degraded to 'team row has no stats blocks' even
        mid-season. ``scripts/diagnose_mlb_team_stats.py`` Probe 3 confirmed this
        endpoint returns real splits; Probe 5 reproduced the broken hydrate."""
        if statsapi is None:
            return {}
        try:
            resp = statsapi.get("team_stats", {
                "teamId": team_id, "stats": "season", "group": group,
                "season": season,
            })
        except Exception as exc:  # noqa: BLE001
            log.warning("mlb: team %s %s season stats fetch failed: %s",
                        team_id, group, exc)
            return {}
        blocks = (resp or {}).get("stats", []) or []
        if not blocks:
            log.warning("mlb: team %s %s season=%s — team_stats returned no stat "
                        "blocks (keys=%s)", team_id, group, season,
                        list((resp or {}).keys()))
            return {}
        for block in blocks:
            grp = ((block.get("group") or {}).get("displayName") or "").lower()
            if grp and grp != group:
                continue
            splits = block.get("splits") or []
            if splits:
                return splits[0].get("stat", {}) or {}
            log.warning("mlb: team %s %s season=%s — stat block has empty splits "
                        "(no season data yet?)", team_id, group, season)
        return {}

    def _team_record(self, team_id: int, season: int) -> dict:
        """W/L + split records for a team from standings, or {} when
        unavailable. Standings group records by division, so we scan every
        division for the matching team id."""
        if statsapi is None:
            return {}
        try:
            data = statsapi.standings_data(season=season)
        except Exception as exc:  # noqa: BLE001
            log.info("mlb: standings(%s) failed: %s", season, exc)
            return {}
        for division in (data or {}).values():
            for team in (division or {}).get("teams", []) or []:
                if team.get("team_id") == team_id or team.get("id") == team_id:
                    return {
                        "wins": team.get("w"),
                        "losses": team.get("l"),
                        "last_ten": team.get("last_ten"),
                        "home": team.get("home"),
                        "away": team.get("away"),
                    }
        return {}

    @staticmethod
    def _first_stat_block(data: dict) -> dict:
        """Pull the flat season ``stats`` dict from a player_stat_data payload,
        tolerant of the library's nested shape."""
        if not isinstance(data, dict):
            return {}
        stats = data.get("stats")
        if isinstance(stats, list) and stats:
            block = stats[0]
            if isinstance(block, dict):
                return block.get("stats") or block.get("stat") or {}
        if isinstance(stats, dict):
            return stats
        return {}
