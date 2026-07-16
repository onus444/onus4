"""Home/away splits — the player's own venue lean, shrunk hard.

Single responsibility: from the game-log rows the substrate already fetches
(each row now carrying ``home`` when ESPN's log metadata says which side the
game was), compute a small bounded factor for tonight's venue: a player whose
per-minute production genuinely differs at home vs away gets a nudge in the
right direction. Ten-to-twenty games of splits is thin evidence, so the read
is shrunk to a fraction and clamped tight — a flavor, never a thesis.

Pure math; None-tolerant (rows without a ``home`` flag are simply excluded).
"""

from __future__ import annotations

# Need this many played games on EACH side before the split says anything.
_MIN_SIDE_GAMES = 4
# How much of the observed split ratio is applied, and the hard bounds.
_WEIGHT = 0.3
_FACTOR_LO, _FACTOR_HI = 0.94, 1.06


def home_away_factor(rows: list | None, tonight_home: bool | None,
                     stat_key: str) -> float:
    """The venue multiplier for tonight: the player's per-minute rate on
    tonight's side vs their overall rate, shrunk and clamped. 1.0 when the
    venue is unknown or either side's sample is thin."""
    if tonight_home is None:
        return 1.0
    side_min = side_val = all_min = all_val = 0.0
    side_games = 0
    for r in rows or []:
        m, v, h = r.get("min"), r.get(stat_key), r.get("home")
        if m is None or v is None or float(m) <= 0.0:
            continue
        all_min += float(m)
        all_val += float(v)
        if h is None:
            continue
        if bool(h) == bool(tonight_home):
            side_games += 1
            side_min += float(m)
            side_val += float(v)
    other_games = sum(1 for r in rows or []
                      if r.get("home") is not None
                      and bool(r["home"]) != bool(tonight_home)
                      and r.get("min") and float(r["min"]) > 0.0
                      and r.get(stat_key) is not None)
    if side_games < _MIN_SIDE_GAMES or other_games < _MIN_SIDE_GAMES \
            or side_min <= 0.0 or all_min <= 0.0 or all_val <= 0.0:
        return 1.0
    side_rate = side_val / side_min
    all_rate = all_val / all_min
    if all_rate <= 0.0:
        return 1.0
    shrunk = 1.0 + _WEIGHT * (side_rate / all_rate - 1.0)
    return round(max(_FACTOR_LO, min(_FACTOR_HI, shrunk)), 4)
