"""Drivers — the engine's ordered pick of what MATERIALLY moved an angle.

Single responsibility: read the curated evidence factors (``output_feed.evidence``
shape — plain multipliers/values) and return the 2-3 that actually moved this
angle, most material first, each as a render-ready chip:

    {key, label, detail, direction, magnitude}

so the site draws a clean "why" chip row without parsing prose. Only material
factors survive a per-factor threshold — an angle where nothing deviated returns
an empty list (an honest "no standout factor" is better than ten 1.0 chips).

``direction`` is "for" (this factor pushes toward the side we called) or
"against". Because a factor is a multiplier on the projection, a >1 factor
supports an OVER call and a <1 factor supports an UNDER — so direction depends
on both the factor and the side. ``magnitude`` is the absolute deviation from
neutral (0 = neutral), for sizing/sorting.

Pure: evidence dict + side in, list out. No I/O, no sport knowledge.
"""

from __future__ import annotations

# How far from neutral a factor must move before it's worth a chip.
_MIN_MAGNITUDE = 0.02          # 2% for a multiplier factor
_MIN_MARGIN_PTS = 6.0         # expected margin only matters past a blowout edge
_MIN_STEAM = 0.03            # matches the steam-gate threshold
# The most chips a card shows — the top few, never a wall.
_MAX_DRIVERS = 3

# One spec per driver: (evidence key, chip label, plain-sentence template). The
# template gets the factor value; ``{dir}`` renders 'boosts'/'trims' by sign.
_SPECS = (
    ("opponent_matchup", "opponent_factor", "Matchup edge",
     "The opponent's defense for this stat {dir} the projection."),
    ("usage", "usage_factor", "Usage bump",
     "Teammates ruled out free up production for this player."),
    ("returning", "returning_factor", "Teammate back",
     "A returning teammate reclaims usage, trimming this projection."),
    ("blowout_minutes", "blowout_minutes_factor", "Blowout risk",
     "A likely lopsided game trims expected minutes."),
    ("pace", "pace_factor", "Pace",
     "Tonight's total points to a {pace} game than average."),
    ("rest", "rest_factor", "Schedule spot",
     "This team's rest/travel situation {dir} output."),
    ("venue", "venue_factor", "Home/away split",
     "This player's own venue split {dir} this stat."),
    # Baseball factors (public aliases stamped by the MLB niche's
    # public_factors module) — same chip mechanics, so both sports' cards draw
    # the same "why" row.
    ("opposing_pitcher", "opposing_pitcher_factor", "Opposing pitcher",
     "Today's opposing starter {dir} this projection."),
    ("platoon", "platoon_factor", "Platoon split",
     "The batter-vs-pitcher handedness matchup {dir} this stat."),
    ("park", "park_factor", "Park",
     "Today's park {dir} this stat."),
    ("statcast", "statcast_factor", "Statcast form",
     "Underlying quality-of-contact form {dir} the projection."),
    ("pitch_mix", "pitch_mix_factor", "Pitch mix",
     "The pitcher's arsenal vs this profile {dir} the projection."),
    ("umpire", "umpire_factor", "Umpire",
     "The home-plate umpire's environment {dir} this stat."),
    ("opponent_lineup", "opponent_lineup_factor", "Opposing lineup",
     "The opposing lineup's profile {dir} the projection."),
    # Soccer.
    ("game_script", "game_script_factor", "Game script",
     "The match's expected shape {dir} this player's workload."),
)


def derive_drivers(evidence: dict | None, side: str | None = None) -> list[dict]:
    """The ordered, material drivers for one angle (most material first, capped).
    ``side`` ('YES'/'NO') resolves for/against; absent → the raw factor
    direction (>1 = 'for'). Empty when nothing deviated materially."""
    ev = evidence or {}
    over = str(side or "YES").upper() in ("YES", "OVER")
    out: list[dict] = []

    for key, ekey, label, template in _SPECS:
        f = _num(ev.get(ekey))
        if f is None:
            continue
        mag = round(abs(f - 1.0), 4)
        if mag < _MIN_MAGNITUDE:
            continue
        boosts = f > 1.0                      # the factor lifts the projection
        # Direction relative to OUR side: a lift supports an over, a cut an under.
        direction = "for" if (boosts == over) else "against"
        detail = template.format(
            dir=("boosts" if boosts else "trims"),
            pace=("faster" if boosts else "slower"))
        out.append({"key": key, "label": label, "detail": detail,
                    "direction": direction, "magnitude": mag})

    # Expected margin — a context chip (not a multiplier), only past a real edge.
    margin = _num(ev.get("expected_margin"))
    if margin is not None and abs(margin) >= _MIN_MARGIN_PTS:
        out.append({
            "key": "game_script", "label": "Game script",
            "detail": f"Market expects a ~{abs(margin):.0f}-point margin — "
                      "blowout risk on late minutes.",
            "direction": "against" if over else "for",
            "magnitude": round(abs(margin) / 100.0, 4)})

    # Steam — the market moving against us since our early call is a real demotion.
    steam = _num(ev.get("steam_move"))
    if steam is not None and abs(steam) >= _MIN_STEAM:
        supports = steam > 0                  # positive = market came TO our side
        out.append({
            "key": "steam", "label": "Line move",
            "detail": ("The market moved toward our side after our call."
                       if supports else
                       "The market moved AGAINST our side after our call."),
            "direction": "for" if supports else "against",
            "magnitude": round(abs(steam), 4)})

    out.sort(key=lambda d: d["magnitude"], reverse=True)
    return out[:_MAX_DRIVERS]


def _num(v):
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None
