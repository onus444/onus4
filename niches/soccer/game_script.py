"""Game script — what the market expects the match to LOOK like.

Single responsibility: turn the 3-way board (the E0 probe confirmed The Odds
API serves EPL h2h as win / DRAW / win) plus the total into the environment
factors every player prop is scaled by. This is basketball's margin/pace read
translated into soccer's language, and the draw is real information — not a
rounding error to be normalized away.

Three factors come out of it:

* **tempo** — the match total vs the league-average total. A 3.5-goal game
  produces more shots, more saves, more of everything than a 2.0-goal game.
* **supremacy** — how dominant this side is expected to be, from the win
  probabilities. A heavy favourite takes more shots (they hold the ball and
  attack); the underdog's forwards see less of it, but their KEEPER sees far
  more — which is why supremacy is applied with opposite sign for saves.
* **draw risk** — a match the market thinks is tight is a cagey, lower-event
  match: it suppresses volume for both sides.

Pure functions over plain numbers; the niche fetches the board, this reads
it. Every factor degrades to a neutral 1.0 when the board is cold — a missing
price never invents a game script.
"""

from __future__ import annotations

# Bounds: the script NUDGES a projection, it never dominates it.
_MIN_F, _MAX_F = 0.80, 1.25
# EPL matches average ~2.75 total goals; the tempo factor measures against it.
LEAGUE_AVG_TOTAL = 2.75
# How strongly the total moves a projection (half-strength: a hot total lifts
# the game's event count, but a player's own rate is the bigger term).
_TEMPO_WEIGHT = 0.5
# How strongly expected dominance moves shot volume / save volume.
_SUPREMACY_WEIGHT = 0.30
# A tight match (high draw probability) suppresses volume — capped small.
_DRAW_WEIGHT = 0.18
_TYPICAL_DRAW = 0.26          # a league-typical 3-way draw price ≈ 26%


def implied_probs(home_dec, draw_dec, away_dec) -> dict | None:
    """The vig-free 1X2 probabilities from three decimal prices. None when
    any leg is missing — a two-way read is not a soccer board."""
    legs = [_num(home_dec), _num(draw_dec), _num(away_dec)]
    if any(p is None or p <= 1.0 for p in legs):
        return None
    raw = [1.0 / p for p in legs]
    book = sum(raw)
    if book <= 0:
        return None
    return {"home": round(raw[0] / book, 4),
            "draw": round(raw[1] / book, 4),
            "away": round(raw[2] / book, 4)}


def tempo_factor(total_point, league_avg: float = LEAGUE_AVG_TOTAL) -> float:
    """The match total vs the league average, at half strength. 1.0 when the
    board carries no total."""
    t = _num(total_point)
    if t is None or t <= 0 or league_avg <= 0:
        return 1.0
    ratio = t / float(league_avg)
    return _clamp(1.0 + (ratio - 1.0) * _TEMPO_WEIGHT)


def supremacy(probs: dict | None, is_home: bool) -> float:
    """This side's expected dominance, signed: +1 ≈ overwhelming favourite,
    -1 ≈ heavy underdog, 0 ≈ even. 0.0 when the board is cold."""
    if not probs:
        return 0.0
    mine = probs.get("home" if is_home else "away")
    theirs = probs.get("away" if is_home else "home")
    if mine is None or theirs is None:
        return 0.0
    return round(max(-1.0, min(1.0, float(mine) - float(theirs))), 4)


def attack_factor(probs: dict | None, is_home: bool,
                  total_point=None) -> float:
    """The multiplier on an ATTACKING prop (shots, SOT, goals, assists): the
    tempo of the match, lifted by this side's expected dominance and trimmed
    when the market expects a tight, cagey game."""
    f = tempo_factor(total_point)
    f *= 1.0 + _SUPREMACY_WEIGHT * supremacy(probs, is_home)
    f *= _draw_trim(probs)
    return _clamp(f)


def saves_factor(probs: dict | None, is_home: bool,
                 total_point=None) -> float:
    """The multiplier on a GOALKEEPER-saves prop. Same tempo, but supremacy
    flips sign: the underdog's keeper is the busy one — exactly the asymmetry
    that makes saves props predictable."""
    f = tempo_factor(total_point)
    f *= 1.0 - _SUPREMACY_WEIGHT * supremacy(probs, is_home)
    f *= _draw_trim(probs)
    return _clamp(f)


def _draw_trim(probs: dict | None) -> float:
    """A match the market thinks is unusually likely to end level is a
    low-event match. Neutral at a typical draw price."""
    if not probs:
        return 1.0
    d = _num(probs.get("draw"))
    if d is None:
        return 1.0
    return 1.0 - _DRAW_WEIGHT * (d - _TYPICAL_DRAW)


def _clamp(f: float) -> float:
    return round(max(_MIN_F, min(_MAX_F, float(f))), 4)


def _num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None
