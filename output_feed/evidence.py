"""The typed, documented factor object a published angle carries — feed.evidence.

Single responsibility: pull the model's factor stamps off an internal angle card
into ONE curated, documented object the site can render an expand view from
reliably — instead of reaching into the model's sprawling internal evidence dict
and guessing at keys. Every field here is a stable public contract with a known
unit; the internal evidence dict stays private and free to change.

Sport-agnostic and pure: a card in, a flat dict out. Absent factors are absent
(the site treats a missing key as "not a factor for this angle"), never faked.
"""

from __future__ import annotations

# The public factor fields, each with its unit/meaning — the site's source of
# truth for the expand view. A field is a MULTIPLIER on the projection unless
# noted; 1.0 means neutral (that factor didn't move this angle).
EVIDENCE_FIELDS: dict[str, str] = {
    "opponent_factor": "multiplier — this stat vs the opponent's defense for it "
                       "(>1 favors the over, <1 the under); 1.0 = neutral",
    "usage_factor": "multiplier — lift from teammates ruled OUT (>1); 1.0 = none",
    "returning_factor": "multiplier — deflation from a teammate RETURNING "
                        "(<1); 1.0 = none",
    "blowout_minutes_factor": "multiplier on projected minutes from blowout risk "
                              "(<1 trims a likely blowout); 1.0 = competitive",
    "expected_margin": "points — the market-implied expected win margin "
                       "(absolute); drives the minutes haircut",
    "base_minutes": "minutes — the recency-weighted projection BEFORE the "
                    "blowout haircut",
    "projected_minutes": "minutes — the FINAL projected minutes the model priced "
                         "with (after correction + blowout)",
    "pace_factor": "multiplier — tonight's total vs the league average total "
                   "(>1 faster); 1.0 = average",
    "rest_factor": "multiplier — schedule spot (B2B / 3-in-4 / road trims; real "
                   "rest lifts); 1.0 = neutral",
    "venue_factor": "multiplier — the player's own home/away split for this stat; "
                    "1.0 = no split / unknown venue",
    "minutes_correction": "minutes — the learned projected-vs-actual bias "
                          "correction applied (signed)",
    "steam_move": "probability — the market's pre-tip move oriented to our side "
                  "(negative = moved AGAINST us since our early call)",
    # Baseball factors (aliased from MLB's internal stamps by
    # niches.mlb.public_factors) — all multipliers, 1.0 = neutral.
    "opposing_pitcher_factor": "multiplier — the opposing starter's effect on "
                               "this stat; 1.0 = neutral",
    "platoon_factor": "multiplier — batter-vs-pitcher handedness split; "
                      "1.0 = neutral",
    "park_factor": "multiplier — tonight's park for this stat; 1.0 = neutral",
    "statcast_factor": "multiplier — Statcast expected-stats form (quality of "
                       "contact / whiffs); 1.0 = neutral",
    "pitch_mix_factor": "multiplier — the pitcher's arsenal vs this batter's "
                        "profile; 1.0 = neutral",
    "umpire_factor": "multiplier — the home-plate umpire's environment for "
                     "this stat; 1.0 = neutral",
    "opponent_lineup_factor": "multiplier — the opposing lineup's profile "
                              "(e.g. team K%); 1.0 = neutral",
    "game_script_factor": "multiplier — the match's expected shape from the "
                          "3-way market (tempo, dominance, draw risk); "
                          "1.0 = neutral",
    "layers_present": "list of strings — the data layers that were WARM when "
                      "this angle was priced (the data-audit ledger; "
                      "operator/audit field, not a render target)",
}

# The factor keys that live on the card's internal ``evidence`` dict.
_FROM_EVIDENCE = (
    "opponent_factor", "usage_factor", "returning_factor",
    "blowout_minutes_factor", "expected_margin", "base_minutes",
    "projected_minutes", "pace_factor", "rest_factor", "venue_factor",
    "minutes_correction",
    "opposing_pitcher_factor", "platoon_factor", "park_factor",
    "statcast_factor", "pitch_mix_factor", "umpire_factor",
    "opponent_lineup_factor", "game_script_factor",
)
# Factor keys that live on the card TOP LEVEL (stamped after the thesis built).
_FROM_CARD = ("steam_move",)


def feed_evidence(card: dict | None) -> dict:
    """The public factor object for one angle card: the documented factors that
    are present, each a plain number. Absent factors are omitted. Never raises.
    ``layers_present`` (the data-audit ledger) is the one documented
    NON-numeric field — a list of strings carried through verbatim."""
    card = card or {}
    ev = card.get("evidence") or {}
    out: dict = {}
    for key in _FROM_EVIDENCE:
        val = _num(ev.get(key))
        if val is not None:
            out[key] = val
    for key in _FROM_CARD:
        val = _num(card.get(key))
        if val is not None:
            out[key] = val
    layers = ev.get("layers_present")
    if isinstance(layers, (list, tuple)) and layers:
        out["layers_present"] = [str(l) for l in layers]
    return out


def _num(v):
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None
