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
