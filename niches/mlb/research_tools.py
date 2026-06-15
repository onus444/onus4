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

from data_sources import get_source
from niches.mlb.known_teams import team_context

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
    inject fakes."""

    def __init__(self, resolver, source_getter: Callable[[str], object] | None = None):
        self.resolver = resolver
        self._get_source = source_getter or get_source

    # ----------------------------------------------------------- registry
    def tools(self) -> dict:
        """``{tool_name: {"definition": <schema>, "handler": callable}}``."""
        return {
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
        }

    # ----------------------------------------------------------- handlers
    def get_weather_for_game(self, tool_input: dict) -> dict:
        code = str(tool_input.get("team_short_code", "")).strip()
        ctx = self._team_ctx(code)
        if ctx is None:
            return {"error": f"unresolved team short code {code!r}"}
        if ctx.get("is_dome"):
            return {"team": code, "stadium": ctx.get("stadium"),
                    "is_dome": True,
                    "note": "indoor/closed-roof stadium — weather not a factor"}
        source = self._get_source("open_meteo")
        if source is None or not hasattr(source, "get_game_time_weather"):
            return {"error": "open_meteo source unavailable",
                    "stadium": ctx.get("stadium")}
        weather = source.get_game_time_weather(
            ctx["stadium_lat"], ctx["stadium_lng"],
            tool_input.get("game_datetime_utc"))
        if not weather:
            return {"team": code, "stadium": ctx.get("stadium"),
                    "note": "no game-time forecast available"}
        return {
            "team": code, "stadium": ctx.get("stadium"), "is_dome": False,
            "temperature_f": weather.get("temperature_f"),
            "wind_speed_mph": weather.get("wind_speed_mph"),
            "wind_direction_deg": weather.get("wind_direction_deg"),
            "wind_blowing_out": _wind_blowing_out(
                weather.get("wind_direction_deg")),
            "precipitation_probability": weather.get("precipitation_probability"),
            "weather_description": weather.get("weather_description"),
            "observed_at": weather.get("observed_at"),
        }

    def get_team_injuries(self, tool_input: dict) -> dict:
        code = str(tool_input.get("team_short_code", "")).strip()
        ctx = self._team_ctx(code)
        if ctx is None:
            return {"error": f"unresolved team short code {code!r}"}
        espn_id = ctx.get("espn_team_id")
        source = self._get_source("espn_api")
        if source is None or not hasattr(source, "get_team_injuries"):
            return {"error": "espn_api source unavailable", "team": code}
        injuries = source.get_team_injuries(espn_id)
        return {"team": code, "espn_team_id": espn_id,
                "injury_count": len(injuries),
                "injuries": [
                    {"player": i.get("player"), "position": i.get("position"),
                     "status": i.get("status"),
                     "description": i.get("description")}
                    for i in injuries]}

    def get_team_splits(self, tool_input: dict) -> dict:
        code = str(tool_input.get("team_short_code", "")).strip()
        split_type = str(tool_input.get("split_type", "platoon")).strip()
        team = self.resolver.resolve(code) if self.resolver else None
        if team is None:
            return {"error": f"unresolved team short code {code!r}"}
        source = self._get_source("pybaseball_source")
        if source is None or not hasattr(source, "get_team_splits"):
            return {"error": "pybaseball_source unavailable", "team": code}
        result = source.get_team_splits(team.get("kalshi_short") or code,
                                        split_type)
        return {"team": team.get("canonical_name"), "split_type": split_type,
                **(result or {})}

    def get_pitcher_advanced_stats(self, tool_input: dict) -> dict:
        name = str(tool_input.get("player_name", "")).strip()
        if not name:
            return {"error": "player_name required"}
        source = self._get_source("pybaseball_source")
        if source is None or not hasattr(source, "get_pitcher_advanced"):
            return {"error": "pybaseball_source unavailable", "player": name}
        stats = source.get_pitcher_advanced(name)
        if not stats:
            return {"player": name,
                    "note": "no advanced stats found (name mismatch or off-season)"}
        return stats

    # ----------------------------------------------------------- internals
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
