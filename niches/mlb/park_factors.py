"""Static ballpark factors — robust, never-blocks park context for the prop models.

Single responsibility: the canonical, hand-curated HR park factor (normalized to
1.00 = league average), dome flag, and coordinates for all 30 clubs. A STATIC
table on purpose: park factors are stable season to season, while the scraped
source (FanGraphs via pybaseball) goes dark — so this keeps the HR / total-base
models from silently losing their environment, and gives the weather layer the
stadium coordinates it needs. Pure lookups over a dict; never raises.

Values are representative multi-year HR factors; this is a maintainable baseline,
not a live feed. Domes (retractable or fixed) report ``dome=True`` so the weather
layer leaves them neutral.
"""

from __future__ import annotations

from typing import Optional

# canonical team name (lowercased) -> {hr, dome, lat, lng}. ``hr`` is the HR park
# factor, 1.00 = average. Coordinates are the stadium's; omitted/None for the few
# parks where weather is irrelevant (fixed dome).
_PARKS: dict[str, dict] = {
    "colorado rockies": {"hr": 1.18, "dome": False, "lat": 39.756, "lng": -104.994},
    "cincinnati reds": {"hr": 1.16, "dome": False, "lat": 39.097, "lng": -84.507},
    "new york yankees": {"hr": 1.12, "dome": False, "lat": 40.829, "lng": -73.926},
    "philadelphia phillies": {"hr": 1.08, "dome": False, "lat": 39.906, "lng": -75.166},
    "milwaukee brewers": {"hr": 1.07, "dome": True, "lat": 43.028, "lng": -87.971},
    "chicago white sox": {"hr": 1.05, "dome": False, "lat": 41.830, "lng": -87.634},
    "baltimore orioles": {"hr": 1.05, "dome": False, "lat": 39.284, "lng": -76.622},
    "los angeles dodgers": {"hr": 1.04, "dome": False, "lat": 34.074, "lng": -118.240},
    "chicago cubs": {"hr": 1.04, "dome": False, "lat": 41.948, "lng": -87.655},
    "houston astros": {"hr": 1.04, "dome": True, "lat": 29.757, "lng": -95.355},
    "arizona diamondbacks": {"hr": 1.03, "dome": True, "lat": 33.445, "lng": -112.067},
    "atlanta braves": {"hr": 1.02, "dome": False, "lat": 33.890, "lng": -84.468},
    "boston red sox": {"hr": 1.02, "dome": False, "lat": 42.346, "lng": -71.097},
    "texas rangers": {"hr": 1.02, "dome": True, "lat": 32.747, "lng": -97.084},
    "toronto blue jays": {"hr": 1.02, "dome": True, "lat": 43.641, "lng": -79.389},
    "washington nationals": {"hr": 1.01, "dome": False, "lat": 38.873, "lng": -77.007},
    "los angeles angels": {"hr": 1.00, "dome": False, "lat": 33.800, "lng": -117.883},
    "minnesota twins": {"hr": 0.99, "dome": False, "lat": 44.982, "lng": -93.278},
    "cleveland guardians": {"hr": 0.98, "dome": False, "lat": 41.496, "lng": -81.685},
    "new york mets": {"hr": 0.97, "dome": False, "lat": 40.757, "lng": -73.846},
    "st. louis cardinals": {"hr": 0.96, "dome": False, "lat": 38.622, "lng": -90.193},
    "tampa bay rays": {"hr": 0.96, "dome": True, "lat": 27.768, "lng": -82.653},
    "kansas city royals": {"hr": 0.95, "dome": False, "lat": 39.051, "lng": -94.480},
    "miami marlins": {"hr": 0.95, "dome": True, "lat": 25.778, "lng": -80.220},
    "san diego padres": {"hr": 0.94, "dome": False, "lat": 32.707, "lng": -117.157},
    "pittsburgh pirates": {"hr": 0.94, "dome": False, "lat": 40.447, "lng": -80.006},
    "detroit tigers": {"hr": 0.93, "dome": False, "lat": 42.339, "lng": -83.049},
    "seattle mariners": {"hr": 0.92, "dome": True, "lat": 47.591, "lng": -122.333},
    "san francisco giants": {"hr": 0.90, "dome": False, "lat": 37.778, "lng": -122.389},
    "athletics": {"hr": 1.00, "dome": False, "lat": 38.580, "lng": -121.513},
}

# Venue-name fragments → canonical team, so a venue-only meta still resolves.
_VENUE_HINTS: dict[str, str] = {
    "coors": "colorado rockies", "great american": "cincinnati reds",
    "yankee": "new york yankees", "citizens bank": "philadelphia phillies",
    "american family": "milwaukee brewers", "wrigley": "chicago cubs",
    "fenway": "boston red sox", "oracle": "san francisco giants",
    "petco": "san diego padres", "dodger": "los angeles dodgers",
    "rogers": "toronto blue jays", "minute maid": "houston astros",
    "daikin": "houston astros", "comerica": "detroit tigers",
    "t-mobile": "seattle mariners", "pnc": "pittsburgh pirates",
    "camden": "baltimore orioles", "truist": "atlanta braves",
    "citi field": "new york mets", "busch": "st. louis cardinals",
    "kauffman": "kansas city royals", "globe life": "texas rangers",
    "chase field": "arizona diamondbacks", "target field": "minnesota twins",
    "loandepot": "miami marlins", "nationals park": "washington nationals",
}


def _resolve(home_team: Optional[str], venue: Optional[str]) -> Optional[dict]:
    if home_team:
        key = str(home_team).strip().lower()
        if key in _PARKS:
            return _PARKS[key]
        hit = next((v for k, v in _PARKS.items() if key in k or k in key), None)
        if hit:
            return hit
    if venue:
        vl = str(venue).strip().lower()
        for frag, team in _VENUE_HINTS.items():
            if frag in vl:
                return _PARKS.get(team)
    return None


def park_hr_factor(home_team: Optional[str], venue: Optional[str] = None
                   ) -> Optional[float]:
    """The HR park factor (1.00 = average) for the home club / venue, or None when
    the park can't be resolved — so the caller keeps its own fallback."""
    park = _resolve(home_team, venue)
    return park.get("hr") if park else None


def normalize_park_factor(value, *, lo: float = 0.7, hi: float = 1.4) -> float:
    """A park factor as a ~1.0 multiplier, accepting both ~100-scaled (live feed)
    and ~1.0-scaled (static table) inputs, clamped to a sane band. 1.0 when the
    value is missing/invalid. The single rule both prop models normalize through."""
    try:
        pf = float(value)
    except (TypeError, ValueError):
        return 1.0
    if pf <= 0:
        return 1.0
    factor = pf / 100.0 if pf > 5 else pf
    return max(lo, min(hi, factor))


def park_coords(home_team: Optional[str], venue: Optional[str] = None):
    """``(lat, lng)`` for an OUTDOOR park (where weather matters), or None for a
    dome / unresolved park."""
    park = _resolve(home_team, venue)
    if not park or park.get("dome") or park.get("lat") is None:
        return None
    return (park["lat"], park["lng"])
