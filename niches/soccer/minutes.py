"""Expected minutes — soccer's dominant projection risk, isolated.

Single responsibility: how long will this player actually be on the pitch?
Every soccer prop is a per-90 rate scaled by this number, so a wrong minutes
read is a wrong prop — and unlike basketball (where everyone in the rotation
plays), soccer's answer is frequently 90, 65, 20, or **0**: managers rotate
squads hard around midweek fixtures, and an unused substitute settles every
prop at zero.

The estimate blends three honest signals, in priority order:

1. **Availability** (FPL status + the club's stated chance of playing) — an
   'out' player is 0 minutes, full stop; a doubtful one is scaled down.
2. **Role** — the player's own recent starts-per-appearance rate and average
   minutes when he does play. A nailed 90-minute starter and a 20-minute
   impact sub have the same season totals shape but completely different
   props.
3. **Rotation risk** — fixture congestion (a midweek match within a few days,
   before or after) trims a starter's expected minutes, because that's when
   managers rest legs.

Pure functions over plain numbers; the niche fetches, this decides. Every
input is optional and degrades to a neutral read rather than guessing.
"""

from __future__ import annotations

# A full match. Everything is expressed as a fraction of this.
FULL_MATCH = 90.0
# What we assume when we know a player is involved but nothing about his role
# (a fresh signing, a promoted club's squad) — a cautious "rotation option".
_DEFAULT_MINUTES = 55.0
# A player listed doubtful still might start; scale his minutes rather than
# zeroing him (the publish floor + firm-up cutoff handle the rest).
_DOUBTFUL_SCALE = 0.45
# Congestion: a match within this many days (either side) marks a congested
# spot, trimming a heavy-minutes player. Bounded so it nudges, never dominates.
CONGESTION_DAYS = 4
_CONGESTION_TRIM = 0.88
_MIN_TRIM = 0.75


def expected_minutes(*, availability: str | None = None,
                     chance_next: float | None = None,
                     avg_minutes: float | None = None,
                     start_rate: float | None = None,
                     congested: bool = False) -> float:
    """The minutes this player is expected to be on the pitch (0 – 90).

    ``availability``  'active' / 'questionable' / 'out' (FPL status).
    ``chance_next``   the club's stated % chance of playing (0-100), when given.
    ``avg_minutes``   his mean minutes in matches he was involved in.
    ``start_rate``    starts ÷ appearances over the recent sample (0-1).
    ``congested``     a midweek fixture sits within CONGESTION_DAYS.
    """
    if str(availability or "active") == "out":
        return 0.0

    base = _role_minutes(avg_minutes, start_rate)

    # The club's own stated chance is the sharpest availability signal we get.
    if chance_next is not None:
        try:
            base *= max(0.0, min(1.0, float(chance_next) / 100.0))
        except (TypeError, ValueError):
            pass
    elif str(availability or "") == "questionable":
        base *= _DOUBTFUL_SCALE

    # Rotation: congestion costs a heavy-minutes player more than a sub (a
    # 20-minute sub is already rested), so the trim scales with the load.
    if congested and base > 0:
        load = min(1.0, base / FULL_MATCH)
        trim = 1.0 - (1.0 - _CONGESTION_TRIM) * load
        base *= max(_MIN_TRIM, trim)

    return round(max(0.0, min(FULL_MATCH, base)), 1)


def _role_minutes(avg_minutes, start_rate) -> float:
    """Minutes from the player's role: his own average when involved, nudged
    by how often that involvement is a START (a 70-minute average built from
    starts is a different projection than one built from long sub cameos)."""
    avg = _num(avg_minutes)
    rate = _num(start_rate)
    if avg is None:
        # No per-match history: infer from the start rate alone when we have
        # it (a nailed starter ≈ a full match, a bench option ≈ a cameo).
        if rate is None:
            return _DEFAULT_MINUTES
        return 25.0 + 60.0 * max(0.0, min(1.0, rate))
    if rate is None:
        return avg
    # Blend: the recorded average is the anchor; a very high or very low start
    # rate pulls it toward the corresponding archetype, bounded.
    archetype = 25.0 + 60.0 * max(0.0, min(1.0, rate))
    return 0.7 * avg + 0.3 * archetype


def minutes_share(minutes: float | None) -> float:
    """The fraction of a full match a per-90 rate should be scaled by. 0 when
    the player isn't expected to feature — which correctly zeroes every prop
    built on top of it."""
    m = _num(minutes)
    if m is None or m <= 0:
        return 0.0
    return round(min(1.0, m / FULL_MATCH), 4)


def is_congested(kickoff_iso: str | None, fixture_kickoffs,
                 days: int = CONGESTION_DAYS) -> bool:
    """Whether this club plays ANOTHER match within ``days`` either side of
    this kickoff — the rotation-risk signal. False when the calendar is cold
    (never invent congestion)."""
    from core.timefmt import iso_to_epoch
    here = iso_to_epoch(kickoff_iso)
    if here is None:
        return False
    window = float(days) * 86400.0
    for other in fixture_kickoffs or []:
        there = iso_to_epoch(other)
        if there is None:
            continue
        gap = abs(there - here)
        if 0 < gap <= window:              # 0 excludes this match itself
            return True
    return False


def _num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None
