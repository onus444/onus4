"""Retracting published angles that a confirmed lineup contradicts.

Single responsibility: given a CONFIRMED lineup and the angles we already
published for that game, decide which ones are now known to be about a player
who isn't playing. Pure — rows in, angle ids out. The niche does the voiding.

This is the second half of the provisional-read bargain. A batter prop can, in
one narrow case, be published on an assumed plate-appearance count: first
pitch is imminent and no lineup ever posted. That is defensible only if the
read is genuinely provisional — which means when the truth does arrive and
disagrees, the angle has to be pulled rather than left sitting in front of a
buyer. Abstaining at build time and retracting a live card are different
things, and only the second protects someone who already unlocked it.

Deliberately conservative. It fires only on a POSITIVE contradiction: the
lineup says confirmed, both sides are readable, and this player is in neither
batting order. A lineup we can't read, or one still marked unconfirmed, voids
nothing — an absent signal is not evidence of absence.
"""

from __future__ import annotations

from niches.mlb.labels import PITCHER_PROP_TYPES
from niches.mlb.player_names import normalize_player_name

RETRACTION_REASON = "not in the confirmed lineup — voided"


def lineup_player_keys(lineup: dict | None) -> set:
    """Every batter in both posted orders, as normalized name keys. Empty when
    the lineup can't be read — which the caller must treat as "no signal",
    never as "nobody is playing"."""
    keys: set = set()
    for side in ("home", "away"):
        entries = ((lineup or {}).get(side) or {}).get("batting_order") or []
        for entry in entries:
            key = normalize_player_name((entry or {}).get("name") or "")
            if key:
                keys.add(key)
    return keys


def is_readable(lineup: dict | None) -> bool:
    """Whether this lineup is a usable signal: confirmed, and with both sides'
    orders actually populated. Anything less and we stay silent."""
    if not (lineup or {}).get("confirmed"):
        return False
    return all(((lineup or {}).get(side) or {}).get("batting_order")
               for side in ("home", "away"))


def contradicted_angle_ids(lineup: dict | None, published: list | None) -> list:
    """The ids of live BATTER angles whose subject is absent from the confirmed
    lineup. Empty whenever the lineup isn't a usable signal.

    Pitcher props are excluded: their scratch case is a different question
    (is this still the listed starter?) and is already handled separately."""
    if not is_readable(lineup):
        return []
    playing = lineup_player_keys(lineup)
    if not playing:
        return []

    dead = []
    for row in published or []:
        if row.get("invalidated"):
            continue
        if str(row.get("market_type") or "") in PITCHER_PROP_TYPES:
            continue
        key = normalize_player_name(row.get("player") or "")
        if not key:
            continue                    # unnameable → never a positive signal
        if key not in playing and row.get("angle_id") is not None:
            dead.append(row["angle_id"])
    return dead
