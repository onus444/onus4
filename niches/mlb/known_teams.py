"""Canonical MLB team mapping — the highest-leverage data in the MLB niche.

This is DATA, not logic. The MLBTeamResolver consults it BEFORE any live lookup
so the 30-team universe resolves instantly and exactly, with no network calls and
no chance of a wrong match. Keys are normalized (lowercase, stripped) display
names, abbreviations, and common nicknames; values are
``(team_id, canonical_name, kalshi_short)`` where ``team_id`` is the MLB Stats
API id and ``kalshi_short`` is the 2-3 letter code Kalshi uses in MLB tickers.

Built from a per-team alias list rather than a hand-maintained flat dict so every
team gets full coverage (city, nickname, "city nickname", abbreviation, and the
informal handles fans and headlines actually use) without copy-paste drift.
"""

from __future__ import annotations

# (team_id, canonical_name, kalshi_short, [extra aliases])
# The canonical name, the kalshi_short, and the lowercased last word of the
# canonical name (the nickname) are ALWAYS added as aliases automatically; the
# list below adds everything else a market title or operator might type.
_TEAMS: list[tuple[int, str, str, list[str]]] = [
    (108, "Los Angeles Angels", "LAA",
     ["angels", "la angels", "anaheim angels", "los angeles angels of anaheim",
      "halos", "ana"]),
    (109, "Arizona Diamondbacks", "AZ",
     ["diamondbacks", "dbacks", "d-backs", "arizona", "ari", "snakes"]),
    (110, "Baltimore Orioles", "BAL",
     ["orioles", "baltimore", "o's", "os", "birds"]),
    (111, "Boston Red Sox", "BOS",
     ["red sox", "boston", "sox", "bosox", "bo sox"]),
    (112, "Chicago Cubs", "CHC",
     ["cubs", "chicago cubs", "chi cubs", "cubbies", "north siders"]),
    (113, "Cincinnati Reds", "CIN",
     ["reds", "cincinnati", "cincy", "redlegs"]),
    (114, "Cleveland Guardians", "CLE",
     ["guardians", "cleveland", "cleveland indians", "indians", "guards", "cle"]),
    (115, "Colorado Rockies", "COL",
     ["rockies", "colorado", "rox"]),
    (116, "Detroit Tigers", "DET",
     ["tigers", "detroit", "tigs"]),
    (117, "Houston Astros", "HOU",
     ["astros", "houston", "stros", "'stros"]),
    (118, "Kansas City Royals", "KC",
     ["royals", "kansas city", "kc royals", "kcr"]),
    (119, "Los Angeles Dodgers", "LAD",
     ["dodgers", "la dodgers", "los angeles dodgers", "la", "bums", "blue crew"]),
    (120, "Washington Nationals", "WSH",
     ["nationals", "washington", "nats", "was", "wsn"]),
    (121, "New York Mets", "NYM",
     ["mets", "ny mets", "new york mets", "amazins", "metropolitans"]),
    (133, "Athletics", "ATH",
     ["athletics", "oakland athletics", "oakland", "a's", "as", "oak",
      "sacramento athletics"]),
    (134, "Pittsburgh Pirates", "PIT",
     ["pirates", "pittsburgh", "bucs", "buccos"]),
    (135, "San Diego Padres", "SD",
     ["padres", "san diego", "pads", "friars", "sdp"]),
    (136, "Seattle Mariners", "SEA",
     ["mariners", "seattle", "m's", "ms"]),
    (137, "San Francisco Giants", "SF",
     ["giants", "san francisco", "sf giants", "sfg"]),
    (138, "St. Louis Cardinals", "STL",
     ["cardinals", "st louis", "st. louis", "saint louis", "cards", "redbirds"]),
    (139, "Tampa Bay Rays", "TB",
     ["rays", "tampa bay", "tampa", "devil rays", "tbr"]),
    (140, "Texas Rangers", "TEX",
     ["rangers", "texas"]),
    (141, "Toronto Blue Jays", "TOR",
     ["blue jays", "toronto", "jays", "bluejays"]),
    (142, "Minnesota Twins", "MIN",
     ["twins", "minnesota", "twinkies"]),
    (143, "Philadelphia Phillies", "PHI",
     ["phillies", "philadelphia", "phils", "fightins"]),
    (144, "Atlanta Braves", "ATL",
     ["braves", "atlanta"]),
    (145, "Chicago White Sox", "CWS",
     ["white sox", "chicago white sox", "chi white sox", "chisox", "south siders",
      "chw"]),
    (146, "Miami Marlins", "MIA",
     ["marlins", "miami", "florida marlins", "fish"]),
    (147, "New York Yankees", "NYY",
     ["yankees", "ny yankees", "new york yankees", "yanks", "bronx bombers",
      "bombers", "pinstripes"]),
    (158, "Milwaukee Brewers", "MIL",
     ["brewers", "milwaukee", "brew crew", "crew", "brewcrew"]),
]


# --------------------------------------------------------------------------
# Per-team home-stadium context (Sprint 14). DATA, not logic — the niche owns
# its per-entity context (SRP: stadium coords live HERE, never inside a generic
# data source). Keyed by MLB Stats API team_id. Fields:
#   stadium      — venue name
#   stadium_lat / stadium_lng — decimal-degree coordinates for the weather feed
#   is_dome      — True for fixed domes AND retractable roofs that are typically
#                  closed (HOU/ARI/TEX/TOR/MIA/MIL/TB). The model SKIPS the
#                  weather lookup for these. T-Mobile Park (SEA) is a retractable
#                  cover that plays open-air, so it stays False (weather matters).
#   espn_team_id — ESPN's id for this team (different from the Stats API id);
#                  used by the espn_api injury/depth endpoints. Populated from the
#                  standard ESPN MLB 1-30 mapping; run
#                  scripts/discover_espn_team_ids.py in a networked environment to
#                  re-confirm.
#
# NOTE on relocations (as of 2025-26): the Athletics play at Sutter Health Park
# in West Sacramento (outdoor) through ~2027; the coordinates below reflect that.
# Tampa Bay's Tropicana Field was storm-damaged in 2024 and the Rays used an
# outdoor temporary site in 2025 — the canonical dome is kept here; re-confirm if
# the niche starts seeing wrong weather behavior for TB.
_TEAM_META: dict[int, dict] = {
    108: {"stadium": "Angel Stadium", "stadium_lat": 33.8003,
          "stadium_lng": -117.8827, "is_dome": False, "espn_team_id": 3},
    109: {"stadium": "Chase Field", "stadium_lat": 33.4453,
          "stadium_lng": -112.0667, "is_dome": True, "espn_team_id": 29},
    110: {"stadium": "Oriole Park at Camden Yards", "stadium_lat": 39.2839,
          "stadium_lng": -76.6217, "is_dome": False, "espn_team_id": 1},
    111: {"stadium": "Fenway Park", "stadium_lat": 42.3467,
          "stadium_lng": -71.0972, "is_dome": False, "espn_team_id": 2},
    112: {"stadium": "Wrigley Field", "stadium_lat": 41.9484,
          "stadium_lng": -87.6553, "is_dome": False, "espn_team_id": 16},
    113: {"stadium": "Great American Ball Park", "stadium_lat": 39.0975,
          "stadium_lng": -84.5069, "is_dome": False, "espn_team_id": 17},
    114: {"stadium": "Progressive Field", "stadium_lat": 41.4962,
          "stadium_lng": -81.6852, "is_dome": False, "espn_team_id": 5},
    115: {"stadium": "Coors Field", "stadium_lat": 39.7559,
          "stadium_lng": -104.9942, "is_dome": False, "espn_team_id": 27},
    116: {"stadium": "Comerica Park", "stadium_lat": 42.3390,
          "stadium_lng": -83.0485, "is_dome": False, "espn_team_id": 6},
    117: {"stadium": "Daikin Park", "stadium_lat": 29.7572,
          "stadium_lng": -95.3556, "is_dome": True, "espn_team_id": 18},
    118: {"stadium": "Kauffman Stadium", "stadium_lat": 39.0517,
          "stadium_lng": -94.4803, "is_dome": False, "espn_team_id": 7},
    119: {"stadium": "Dodger Stadium", "stadium_lat": 34.0739,
          "stadium_lng": -118.2400, "is_dome": False, "espn_team_id": 19},
    120: {"stadium": "Nationals Park", "stadium_lat": 38.8730,
          "stadium_lng": -77.0074, "is_dome": False, "espn_team_id": 20},
    121: {"stadium": "Citi Field", "stadium_lat": 40.7571,
          "stadium_lng": -73.8458, "is_dome": False, "espn_team_id": 21},
    133: {"stadium": "Sutter Health Park", "stadium_lat": 38.5803,
          "stadium_lng": -121.5119, "is_dome": False, "espn_team_id": 11},
    134: {"stadium": "PNC Park", "stadium_lat": 40.4469,
          "stadium_lng": -80.0057, "is_dome": False, "espn_team_id": 23},
    135: {"stadium": "Petco Park", "stadium_lat": 32.7073,
          "stadium_lng": -117.1566, "is_dome": False, "espn_team_id": 25},
    136: {"stadium": "T-Mobile Park", "stadium_lat": 47.5914,
          "stadium_lng": -122.3325, "is_dome": False, "espn_team_id": 12},
    137: {"stadium": "Oracle Park", "stadium_lat": 37.7786,
          "stadium_lng": -122.3893, "is_dome": False, "espn_team_id": 26},
    138: {"stadium": "Busch Stadium", "stadium_lat": 38.6226,
          "stadium_lng": -90.1928, "is_dome": False, "espn_team_id": 24},
    139: {"stadium": "Tropicana Field", "stadium_lat": 27.7683,
          "stadium_lng": -82.6534, "is_dome": True, "espn_team_id": 30},
    140: {"stadium": "Globe Life Field", "stadium_lat": 32.7473,
          "stadium_lng": -97.0847, "is_dome": True, "espn_team_id": 13},
    141: {"stadium": "Rogers Centre", "stadium_lat": 43.6414,
          "stadium_lng": -79.3894, "is_dome": True, "espn_team_id": 14},
    142: {"stadium": "Target Field", "stadium_lat": 44.9817,
          "stadium_lng": -93.2776, "is_dome": False, "espn_team_id": 9},
    143: {"stadium": "Citizens Bank Park", "stadium_lat": 39.9061,
          "stadium_lng": -75.1665, "is_dome": False, "espn_team_id": 22},
    144: {"stadium": "Truist Park", "stadium_lat": 33.8908,
          "stadium_lng": -84.4678, "is_dome": False, "espn_team_id": 15},
    145: {"stadium": "Rate Field", "stadium_lat": 41.8299,
          "stadium_lng": -87.6338, "is_dome": False, "espn_team_id": 4},
    146: {"stadium": "loanDepot park", "stadium_lat": 25.7780,
          "stadium_lng": -80.2197, "is_dome": True, "espn_team_id": 28},
    147: {"stadium": "Yankee Stadium", "stadium_lat": 40.8296,
          "stadium_lng": -73.9262, "is_dome": False, "espn_team_id": 10},
    158: {"stadium": "American Family Field", "stadium_lat": 43.0280,
          "stadium_lng": -87.9712, "is_dome": True, "espn_team_id": 8},
}


# --------------------------------------------------------------------------
# Cross-source team identity (Phase A). The MLB Stats API ``team_id`` is the
# hub; these map a team to the identifiers OTHER providers use so a game named
# by The Odds API ("New York Yankees") or SportsDataIO ("NYY") resolves to the
# exact same team_id with no fuzzy guessing. DATA, not logic.
#
# The Odds API uses full team display names — those already match the canonical
# name and the alias list, so ``known_team()`` resolves them directly; the
# canonical name IS the odds_api_name. SportsDataIO uses a short ``Key`` that
# equals the Kalshi short for all but two teams (Arizona, Athletics), captured
# as overrides below.
_SPORTSDATAIO_KEY_OVERRIDES: dict[int, str] = {
    109: "ARI",   # Kalshi AZ
    133: "OAK",   # Kalshi ATH (Athletics)
}


def _sportsdataio_keys() -> dict[int, str]:
    out: dict[int, str] = {}
    for team_id, _canonical, short, _aliases in _TEAMS:
        out[team_id] = _SPORTSDATAIO_KEY_OVERRIDES.get(team_id, short)
    return out


def _build() -> dict[str, tuple[int, str, str]]:
    out: dict[str, tuple[int, str, str]] = {}
    for team_id, canonical, short, aliases in _TEAMS:
        value = (team_id, canonical, short)
        keys = {
            canonical.lower(),
            short.lower(),
            canonical.split()[-1].lower(),   # nickname (last word)
        }
        keys.update(a.lower().strip() for a in aliases)
        for key in keys:
            out[key] = value
    return out


KNOWN_TEAMS: dict[str, tuple[int, str, str]] = _build()

# All 30 kalshi short codes, for the ticker parser's team-string splitter.
KNOWN_SHORTS: frozenset[str] = frozenset(s for _, _, s, _ in _TEAMS)

# team_id → kalshi_short, for resolving Stats-API ids back to ticker codes.
SHORT_BY_ID: dict[int, str] = {tid: s for tid, _, s, _ in _TEAMS}

# team_id → SportsDataIO team Key, and its reverse, for the identity crosswalk.
SPORTSDATAIO_KEY_BY_ID: dict[int, str] = _sportsdataio_keys()
ID_BY_SPORTSDATAIO_KEY: dict[str, int] = {
    key: tid for tid, key in SPORTSDATAIO_KEY_BY_ID.items()}
# team_id → canonical full name (the string The Odds API uses).
CANONICAL_NAME_BY_ID: dict[int, str] = {tid: name for tid, name, _, _ in _TEAMS}


def known_team(alias: str) -> tuple[int, str, str] | None:
    """Resolve an alias to ``(team_id, canonical_name, kalshi_short)``, or None.
    Pure lookup, case-insensitive, no I/O."""
    if not alias:
        return None
    return KNOWN_TEAMS.get(alias.lower().strip())


def valid_short_codes() -> set[str]:
    """The set of every canonical Kalshi short code for MLB teams. A pure
    derivation from the team table (never a second source of truth) — used by
    the ticker parser's team-string splitter."""
    return set(KNOWN_SHORTS)


def team_context(team_id: int) -> dict | None:
    """Home-stadium context for a team_id: ``{stadium, stadium_lat,
    stadium_lng, is_dome, espn_team_id}``, or None for an unknown id. Pure
    lookup, no I/O. This is the niche's per-entity context the enriched
    match_winner model and the AI research tools consult for weather (stadium
    coords + dome flag) and injuries (espn_team_id)."""
    meta = _TEAM_META.get(int(team_id)) if team_id is not None else None
    return dict(meta) if meta else None


def espn_team_id(team_id: int) -> int | None:
    """ESPN's team id for an MLB Stats API team_id, or None."""
    ctx = team_context(team_id)
    return ctx.get("espn_team_id") if ctx else None


def team_by_sportsdataio_key(key: str) -> tuple[int, str, str] | None:
    """Resolve a SportsDataIO team ``Key`` (e.g. "NYY", "OAK") to
    ``(team_id, canonical_name, kalshi_short)``, or None. Pure lookup, no I/O."""
    if not key:
        return None
    team_id = ID_BY_SPORTSDATAIO_KEY.get(str(key).upper().strip())
    if team_id is None:
        return None
    return (team_id, CANONICAL_NAME_BY_ID[team_id], SHORT_BY_ID[team_id])


def sportsdataio_key(team_id: int) -> str | None:
    """SportsDataIO team Key for an MLB Stats API team_id, or None."""
    return SPORTSDATAIO_KEY_BY_ID.get(int(team_id)) if team_id is not None \
        else None
