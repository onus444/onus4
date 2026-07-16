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
}

# The factor keys that live on the card's internal ``evidence`` dict.
_FROM_EVIDENCE = (
    "opponent_factor", "usage_factor", "returning_factor",
    "blowout_minutes_factor", "expected_margin", "base_minutes",
    "projected_minutes", "pace_factor", "rest_factor", "venue_factor",
    "minutes_correction",
)
# Factor keys that live on the card TOP LEVEL (stamped after the thesis built).
_FROM_CARD = ("steam_move",)


def feed_evidence(card: dict | None) -> dict:
    """The public factor object for one angle card: the documented factors that
    are present, each a plain number. Absent factors are omitted. Never raises."""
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
    return out


def _num(v):
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None
