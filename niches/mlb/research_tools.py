"""MLB-specific AI research tools.

Sprint 14, user's wording: data sources stay generic; "how mlb should use them
is very much all together, for as much data as possible." This module is the
MLB side of that — it hands the AI researcher four high-value tools that wrap
the three generic enrichment sources (open_meteo, espn_api, pybaseball_source)
with MLB context (stadium coordinates, dome flags, ESPN team ids) the sources
themselves don't (and shouldn't) know about.

The orchestrator registers these via the generic ``Niche.research_tools()``
hook and dispatches by tool name through a registry — it never learns these are
"MLB tools." Each handler resolves its data source at CALL time and degrades to
a structured "unavailable" payload (never an exception) when a source is missing
or unhealthy, so the AI keeps researching with whatever it can get.
"""

from __future__ import annotations

import logging
from typing import Callable, Optional

from data_normalization.normalizers.espn_api import ESPNAPINormalizer
from data_normalization.normalizers.open_meteo import OpenMeteoNormalizer
from data_normalization.normalizers.pybaseball import PyBaseballNormalizer
from data_sources import get_source
from niches.mlb.game_resolution import UNRESOLVED_TEAMS, MLBGameResolver
from niches.mlb.known_teams import team_context
from niches.mlb.player_names import normalize_player_name
from niches.mlb.ticker_parser import parse_mlb_ticker

# Live-feed empty reasons that mean "the feed FAILED" (vs. legitimately
# reporting no injuries) — only these justify falling back to persisted state.
_FEED_FAILURE_REASONS = ("source_unavailable", "disabled", "rate_limited",
                         "parse_error")

log = logging.getLogger(__name__)


# Wind blowing roughly toward the outfield (out of the park) boosts HRs. A
# stadium's true outfield bearing varies, but "from the SW/S/SE quadrant" is a
# reasonable, generic out-blowing heuristic the AI can refine with park knowledge.
def _wind_blowing_out(direction_deg) -> Optional[bool]:
    if direction_deg is None:
        return None
    try:
        d = float(direction_deg) % 360
    except (TypeError, ValueError):
        return None
    # Meteorological convention: direction is where the wind comes FROM. Wind
    # FROM the south/southwest (~135-225) at most parks blows out toward CF/LF.
    return 135.0 <= d <= 225.0


class MLBResearchTools:
    """Builds the niche's AI research-tool registry. ``resolver`` resolves a
    team short code to ``{team_id, canonical_name, kalshi_short}``; ``source_getter``
    looks a data source up by name (defaults to the global registry) so tests can
    inject fakes.

    Sprint 15: enrichment tools answer through the data-normalization layer, so
    every result carries a canonical ``is_empty``/``empty_reason``/``source``
    contract instead of an ad-hoc ``error`` key — the AI reads ``is_empty`` first
    and knows WHY a source was empty. ``normalizers`` (from the niche) is used
    when supplied; otherwise normalizers are built from ``source_getter`` so the
    parsing of each source's native shape stays in one place (the normalizer),
    never inline here."""

    def __init__(self, resolver,
                 source_getter: Callable[[str], object] | None = None,
                 normalizers: dict | None = None,
                 player_repo=None):
        self.resolver = resolver
        self._get_source = source_getter or get_source
        # Persistent player store (memory.mlb_players) for injury write-through /
        # read-through. None disables persistence — the tool still works live.
        self._players = player_repo
        norms = normalizers or {}
        self._weather = (norms.get("open_meteo")
                         or OpenMeteoNormalizer(self._get_source("open_meteo")))
        self._injuries = (norms.get("espn_api")
                          or ESPNAPINormalizer(self._get_source("espn_api")))
        self._pitching = (norms.get("pybaseball_source")
                          or PyBaseballNormalizer(
                              self._get_source("pybaseball_source")))

    # ----------------------------------------------------------- registry
    def tools(self) -> dict:
        """``{tool_name: {"definition": <schema>, "handler": callable}}``."""
        return {
            "get_game_schedule": {
                "definition": self._schedule_def(),
                "handler": self.get_game_schedule,
            },
            "get_weather_for_game": {
                "definition": self._weather_def(),
                "handler": self.get_weather_for_game,
            },
            "get_team_injuries": {
                "definition": self._injuries_def(),
                "handler": self.get_team_injuries,
            },
            "get_team_splits": {
                "definition": self._splits_def(),
                "handler": self.get_team_splits,
            },
            "get_pitcher_advanced_stats": {
                "definition": self._pitcher_def(),
                "handler": self.get_pitcher_advanced_stats,
            },
            "get_confirmed_lineup": {
                "definition": self._lineup_def(),
                "handler": self.get_confirmed_lineup,
            },
        }

    # ----------------------------------------------------------- handlers
    def get_game_schedule(self, tool_input: dict) -> dict:
        """Confirm which real game a Kalshi ticker refers to. Returns the
        authoritative matchup from the MLB Stats API schedule — the real home/away
        team, venue, start time, gamePk, and probable starters — so the AI never
        has to guess the game from the ticker or stale memory. ``schedule_status``
        tells it how much to trust the answer (matched / mismatch / not_published)."""
        ticker = str(tool_input.get("ticker", "")).strip()
        if not ticker:
            return self._empty("mlb_stats_api", "entity_not_found",
                               "ticker required")
        meta = parse_mlb_ticker(ticker)
        if meta.get("market_type") == "unknown":
            return self._empty("mlb_stats_api", "parse_failed",
                               meta.get("parse_error", ""), ticker=ticker)
        res = MLBGameResolver(
            self.resolver, self._get_source("mlb_stats_api")).resolve(meta)
        empty = res.status == UNRESOLVED_TEAMS
        return {
            "ticker": ticker, "source": "mlb_stats_api", "is_empty": empty,
            "empty_reason": res.status if empty else "ok",
            "empty_detail": res.note if empty else "",
            "schedule_status": res.status,
            "ticker_game_date": meta.get("game_date"),
            "subject_team": meta.get("subject_team"),
            "opponent_team": meta.get("opponent_team"),
            "subject_is_home": res.is_home,
            "home_team_id": res.home_id, "away_team_id": res.away_id,
            "venue": res.venue, "game_datetime_utc": res.game_datetime,
            "game_pk": res.game_pk,
            "probable_pitcher_subject": res.probable_pitcher_subject,
            "probable_pitcher_opponent": res.probable_pitcher_opponent,
            "note": res.note,
        }

    def get_weather_for_game(self, tool_input: dict) -> dict:
        code = str(tool_input.get("team_short_code", "")).strip()
        ctx = self._team_ctx(code)
        if ctx is None:
            return self._empty("open_meteo", "entity_not_found",
                               f"unresolved team short code {code!r}", team=code)
        if ctx.get("is_dome"):
            # A dome is a known, non-empty fact: weather simply doesn't apply.
            return {"team": code, "stadium": ctx.get("stadium"), "is_dome": True,
                    "source": "open_meteo", "is_empty": False,
                    "empty_reason": "ok",
                    "note": "indoor/closed-roof stadium — weather not a factor"}
        snap = self._weather.get_game_weather(
            ctx.get("stadium_lat"), ctx.get("stadium_lng"),
            tool_input.get("game_datetime_utc"), is_outdoor=True)
        out = {"team": code, "stadium": ctx.get("stadium"), "is_dome": False,
               **self._meta_fields(snap.meta)}
        if snap.meta.is_empty:
            return out
        out.update({
            "temperature_f": snap.temperature_f,
            "wind_speed_mph": snap.wind_speed_mph,
            "wind_direction_deg": snap.wind_direction_deg,
            "wind_blowing_out": _wind_blowing_out(snap.wind_direction_deg),
            "precipitation_probability": snap.precipitation_probability,
            "weather_description": snap.extras.get("weather_description"),
            "observed_at": snap.forecast_for,
        })
        return out

    def get_team_injuries(self, tool_input: dict) -> dict:
        code = str(tool_input.get("team_short_code", "")).strip()
        ctx = self._team_ctx(code)
        if ctx is None:
            return self._empty("espn_api", "entity_not_found",
                               f"unresolved team short code {code!r}", team=code)
        espn_id = ctx.get("espn_team_id")
        # The MLB team id (store key) comes from the resolver — team_context
        # carries only stadium/espn fields, not the id it was built from.
        resolved = self.resolver.resolve(code) if self.resolver else None
        team_id = resolved.get("team_id") if resolved else None
        report = self._injuries.get_injuries(espn_id)
        injuries = [
            {"player": i.get("player"), "position": i.get("position"),
             "status": i.get("status"), "description": i.get("description")}
            for i in report.injuries]

        if not report.meta.is_empty and injuries:
            # Live feed has data → it is the source of truth: persist it and
            # clear any stored injury for this team no longer reported.
            self._persist_team_injuries(team_id, code, injuries)
            return {"team": code, "espn_team_id": espn_id,
                    **self._meta_fields(report.meta),
                    "injury_count": len(injuries), "injuries": injuries}

        reason = report.meta.empty_reason
        if reason in _FEED_FAILURE_REASONS:
            # Feed FAILED (not "no injuries") → surface last-known persisted
            # injuries so a known-out player isn't silently dropped this cycle.
            persisted = self._persisted_team_injuries(team_id)
            if persisted:
                return {"team": code, "espn_team_id": espn_id,
                        "source": "mlb_players", "is_empty": False,
                        "empty_reason": "", "from_persisted": True,
                        "as_of": max((p.get("as_of") or "") for p in persisted),
                        "live_feed_reason": reason,
                        "injury_count": len(persisted), "injuries": persisted}
        elif reason == "source_returned_empty":
            # Feed explicitly reports NO injuries → clear stale persisted state.
            self._persist_team_injuries(team_id, code, [])

        return {"team": code, "espn_team_id": espn_id,
                **self._meta_fields(report.meta),
                "injury_count": 0, "injuries": []}

    def _persist_team_injuries(self, team_id, code, injuries) -> None:
        """Write-through the live injury list to the player store and clear any
        previously-stored injury for this team that's no longer reported, so
        recovered players don't linger. No-op without a store or team id."""
        if self._players is None or not team_id:
            return
        keep = []
        try:
            for inj in injuries:
                name = inj.get("player")
                name_key = normalize_player_name(name)
                if not name_key:
                    continue
                keep.append(name_key)
                self._players.set_injury(
                    name_key, status=inj.get("status"),
                    detail=inj.get("description"), team_id=team_id,
                    display_name=name)
            self._players.clear_team_injuries(team_id, keep_name_keys=keep)
        except Exception:  # noqa: BLE001 — persistence must not break research
            log.exception("mlb injuries: persist failed for team_id=%s", team_id)

    def _persisted_team_injuries(self, team_id) -> list[dict]:
        """Last-known injuries for a team from the player store, shaped like the
        live tool payload. [] without a store or team id."""
        if self._players is None or not team_id:
            return []
        try:
            rows = self._players.team_injuries(team_id)
        except Exception:  # noqa: BLE001
            log.exception("mlb injuries: persisted read failed team_id=%s",
                          team_id)
            return []
        return [{"player": r.get("display_name") or r.get("name_key"),
                 "position": r.get("position"), "status": r.get("injury_status"),
                 "description": r.get("injury_detail"),
                 "as_of": r.get("injury_updated_at")} for r in rows]

    def get_team_splits(self, tool_input: dict) -> dict:
        code = str(tool_input.get("team_short_code", "")).strip()
        split_type = str(tool_input.get("split_type", "platoon")).strip()
        team = self.resolver.resolve(code) if self.resolver else None
        if team is None:
            return self._empty("pybaseball_source", "entity_not_found",
                               f"unresolved team short code {code!r}", team=code)
        # Splits have no canonical shape (a free-form table), so this tool reads
        # the source directly but still answers in the canonical meta contract.
        source = self._get_source("pybaseball_source")
        if source is None or not hasattr(source, "get_team_splits"):
            return self._empty("pybaseball_source", "disabled",
                               "pybaseball_source unavailable",
                               team=team.get("canonical_name"),
                               split_type=split_type)
        result = source.get_team_splits(team.get("kalshi_short") or code,
                                        split_type)
        if not result:
            return self._empty("pybaseball_source", "source_returned_empty",
                               "no splits returned",
                               team=team.get("canonical_name"),
                               split_type=split_type)
        return {"team": team.get("canonical_name"), "split_type": split_type,
                "source": "pybaseball_source", "is_empty": False,
                "empty_reason": "ok", **result}

    def get_pitcher_advanced_stats(self, tool_input: dict) -> dict:
        name = str(tool_input.get("player_name", "")).strip()
        if not name:
            return self._empty("pybaseball_source", "entity_not_found",
                               "player_name required")
        stats = self._pitching.get_pitcher_advanced(name)
        out = {"player": name, **self._meta_fields(stats.meta)}
        if not stats.meta.is_empty:
            out.update(stats.extras)
            out["season"] = stats.season
        return out

    def get_confirmed_lineup(self, tool_input: dict) -> dict:
        """Return the posted batting order and listed starters for a game."""
        pk = tool_input.get("game_pk")
        if pk is None:
            ticker = str(tool_input.get("ticker", "")).strip()
            if not ticker:
                return self._empty("mlb_stats_api", "entity_not_found",
                                   "game_pk or ticker required")
            meta = parse_mlb_ticker(ticker)
            if meta.get("market_type") == "unknown":
                return self._empty("mlb_stats_api", "parse_failed",
                                   meta.get("parse_error", ""), ticker=ticker)
            res = MLBGameResolver(
                self.resolver, self._get_source("mlb_stats_api")).resolve(meta)
            if res.game_pk is None:
                return self._empty("mlb_stats_api", "entity_not_found",
                                   res.note or "game not on slate", ticker=ticker)
            pk = res.game_pk
        api = self._get_source("mlb_stats_api")
        if api is None or not hasattr(api, "get_game_lineup"):
            return self._empty("mlb_stats_api", "disabled",
                               "mlb_stats_api unavailable", game_pk=pk)
        try:
            lineup = api.get_game_lineup(int(pk))
        except Exception as exc:  # noqa: BLE001
            log.info("mlb lineup tool: fetch failed pk=%s: %s", pk, exc)
            return self._empty("mlb_stats_api", "parse_error", str(exc),
                               game_pk=pk)
        if not lineup:
            return self._empty("mlb_stats_api", "source_returned_empty",
                               "lineup not posted yet", game_pk=pk)
        return {
            "game_pk": int(pk),
            "source": "mlb_stats_api",
            "is_empty": False,
            "empty_reason": "ok",
            "confirmed": bool(lineup.get("confirmed")),
            "home": _lineup_side_payload(lineup.get("home")),
            "away": _lineup_side_payload(lineup.get("away")),
        }

    # ----------------------------------------------------------- internals
    @staticmethod
    def _meta_fields(meta) -> dict:
        """The canonical contract fields the AI reads first."""
        return {"source": meta.source_name, "is_empty": meta.is_empty,
                "empty_reason": meta.empty_reason,
                "empty_detail": meta.empty_detail}

    @staticmethod
    def _empty(source: str, reason: str, detail: str = "", **extra) -> dict:
        return {"source": source, "is_empty": True, "empty_reason": reason,
                "empty_detail": detail, **extra}

    def _team_ctx(self, short_code: str) -> Optional[dict]:
        """Resolve a short code to its home-stadium context, or None."""
        if not short_code or self.resolver is None:
            return None
        team = self.resolver.resolve(short_code)
        if team is None:
            return None
        return team_context(team.get("team_id"))

    # ----------------------------------------------------------- schemas
    @staticmethod
    def _schedule_def() -> dict:
        return {
            "name": "get_game_schedule",
            "description": (
                "Confirm which real MLB game a Kalshi ticker refers to. Pass the "
                "market ticker (e.g. 'KXMLBGAME-26JUN181410CLEMIL-MIL') and get "
                "back the authoritative matchup from the MLB Stats API: the real "
                "HOME and AWAY team, venue, start time, gamePk, and probable "
                "starting pitchers. The matchup, home/away, venue and probable "
                "starters have ALREADY been resolved and given to you in the "
                "Features block (schedule_status='matched' means validated), so "
                "DO NOT spend a call here just to re-confirm them — only call "
                "this if those facts are missing, or to investigate a suspected "
                "mismatch. 'schedule_status' is "
                "'matched' (trust it), 'mismatch' (the encoded pairing is NOT on "
                "the published slate — do not price), or 'not_published' (the "
                "slate isn't loaded yet; the ticker pairing stands)."),
            "input_schema": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "description": "The Kalshi MLB market ticker."},
                },
                "required": ["ticker"],
            },
        }

    @staticmethod
    def _weather_def() -> dict:
        return {
            "name": "get_weather_for_game",
            "description": ("Get game-time weather forecast for a team's home "
                            "stadium. Returns temperature, wind speed/direction, "
                            "whether wind is blowing out (HR-boosting), and "
                            "precipitation probability. Indoor/closed-roof "
                            "stadiums return is_dome=True (weather is not a "
                            "factor). Pass the HOME team's short code."),
            "input_schema": {
                "type": "object",
                "properties": {
                    "team_short_code": {
                        "type": "string",
                        "description": "Home team Kalshi short code, e.g. 'NYY'."},
                    "game_datetime_utc": {
                        "type": "string",
                        "description": "Game start time, ISO-8601 UTC."},
                },
                "required": ["team_short_code", "game_datetime_utc"],
            },
        }

    @staticmethod
    def _injuries_def() -> dict:
        return {
            "name": "get_team_injuries",
            "description": ("Get a team's current injury list from ESPN. Returns "
                            "players on the IL with status (day-to-day, IL-10, "
                            "IL-15, IL-60) and descriptions. Missing a cleanup "
                            "hitter or the closer materially changes win "
                            "probability — pull this for BOTH teams."),
            "input_schema": {
                "type": "object",
                "properties": {
                    "team_short_code": {
                        "type": "string",
                        "description": "Team Kalshi short code, e.g. 'LAD'."},
                },
                "required": ["team_short_code"],
            },
        }

    @staticmethod
    def _splits_def() -> dict:
        return {
            "name": "get_team_splits",
            "description": ("Get a team's platoon (vs LHP/RHP) or home/away "
                            "splits. Particularly relevant when one starter is "
                            "left-handed against a heavy-platoon lineup."),
            "input_schema": {
                "type": "object",
                "properties": {
                    "team_short_code": {"type": "string"},
                    "split_type": {
                        "type": "string",
                        "enum": ["platoon", "home_away", "monthly"]},
                },
                "required": ["team_short_code", "split_type"],
            },
        }

    @staticmethod
    def _pitcher_def() -> dict:
        return {
            "name": "get_pitcher_advanced_stats",
            "description": ("Get advanced stats for a starting pitcher from "
                            "FanGraphs (FIP, xFIP, SIERA, K%, BB%). These isolate "
                            "skill from luck and are far more predictive than ERA "
                            "over short windows."),
            "input_schema": {
                "type": "object",
                "properties": {
                    "player_name": {
                        "type": "string",
                        "description": "Full pitcher name, e.g. 'Blake Snell'."},
                },
                "required": ["player_name"],
            },
        }

    @staticmethod
    def _lineup_def() -> dict:
        return {
            "name": "get_confirmed_lineup",
            "description": (
                "Get the posted batting order and listed starters for a game. "
                "Returns confirmed=true when MLB has posted the official card, "
                "each side's batting order (slot + player), and the listed "
                "starting pitcher id. Critical for batter props (PA and scratch "
                "veto) and for confirming the strikeout prop's pitcher is still "
                "starting. Pass game_pk from the Features block, or a ticker to "
                "resolve the game first."),
            "input_schema": {
                "type": "object",
                "properties": {
                    "game_pk": {
                        "type": "integer",
                        "description": "MLB Stats API gamePk from Features."},
                    "ticker": {
                        "type": "string",
                        "description": "Kalshi ticker if game_pk is unknown."},
                },
            },
        }


def _lineup_side_payload(side: dict | None) -> dict:
    side = side or {}
    order = [
        {"slot": e.get("order"), "player_id": e.get("player_id"),
         "name": e.get("name")}
        for e in (side.get("batting_order") or [])
    ]
    return {
        "pitcher_id": side.get("pitcher_id"),
        "pitcher_name": side.get("pitcher_name"),
        "batting_order": order,
    }
