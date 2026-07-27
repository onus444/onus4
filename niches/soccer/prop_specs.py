"""The prop registry — every modeled soccer prop, declared in ONE place.

Single responsibility: describe each prop as DATA (a frozen spec) rather than
as branching code, so the thesis builder is written once and a new prop is a
new entry here. This is the upgrade seam: an idea like "keeper claims per
opponent cross" or "defender clearances vs a long-ball side" becomes a spec
with its own λ builder — no change to the thesis, the niche, the staging, the
feed, or any learning loop.

Each spec answers exactly four questions:

  * ``stat``          the vocabulary key (labels/settlement already know it)
  * ``lam_fn``        how to build the Poisson mean from the assembled inputs
  * ``env``           which game-script factor applies ('attack' or 'saves')
  * ``positions``     who is even eligible (a striker has no saves prop)

``lam_fn`` receives one ``PropInputs`` bundle and returns a mean or None
(abstain). Everything downstream — the line resolution, the probability, the
publish floor, the evidence stamp, the learning loops — is identical for
every prop by construction.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from niches.soccer import models
from niches.soccer.priors import blended_rate, has_player_sample, rate_source

# FPL position codes.
GKP, DEF, MID, FWD = "GKP", "DEF", "MID", "FWD"
OUTFIELD = (DEF, MID, FWD)
EVERYONE = (GKP, DEF, MID, FWD)


@dataclass(frozen=True)
class PropInputs:
    """Everything a λ builder may read, assembled once per (player, match) by
    the thesis. Adding an input here makes it available to every future spec —
    the reason a new prop rarely needs new plumbing."""
    position: str | None = None
    minutes_share: float = 0.0
    # Season/prior counting totals for this player, per stat key.
    current_totals: dict = field(default_factory=dict)
    current_minutes: float | None = None
    prior_totals: dict = field(default_factory=dict)
    prior_minutes: float | None = None
    # Per-stat prior minutes. Multi-season priors need this: expected goals
    # weren't published for every season, so a player can have four seasons of
    # saves behind him and only two of xG. Pairing each stat's total with the
    # minutes of the seasons that actually reported it keeps the numerator and
    # denominator over the same games. Falls back to ``prior_minutes``.
    prior_minutes_by_stat: dict = field(default_factory=dict)
    # Match environment.
    env_factor: float = 1.0          # the game-script factor for this prop
    opponent_factor: float = 1.0     # per-stat opponent environment
    # Role flags.
    is_penalty_taker: bool = False
    is_set_piece_taker: bool = False
    # Keeper inputs.
    opp_sot_per90: float | None = None
    save_rate: float | None = None
    team_defensive_env: float | None = None
    # Team context (for future specs: crosses faced, corners won, …).
    team_context: dict = field(default_factory=dict)

    def rate(self, stat: str) -> float:
        """This player's blended, positionally-shrunk per-90 rate for a
        stat — the number every counting prop starts from."""
        return blended_rate(
            stat, self.position,
            current_total=self.current_totals.get(stat),
            current_minutes=self.current_minutes,
            prior_total=self.prior_totals.get(stat),
            prior_minutes=self._prior_minutes(stat))

    def _prior_minutes(self, stat: str):
        """The minutes behind this stat's prior total — per-stat when the
        multi-season store supplied them, else the player's overall."""
        return self.prior_minutes_by_stat.get(stat, self.prior_minutes)

    def rate_source(self, stat: str) -> str:
        """'current' / 'prior' / 'baseline' — where ``rate(stat)`` came from."""
        return rate_source(
            current_total=self.current_totals.get(stat),
            current_minutes=self.current_minutes,
            prior_total=self.prior_totals.get(stat),
            prior_minutes=self._prior_minutes(stat))

    def rate_is_real(self, stat: str) -> bool:
        """Whether ``rate(stat)`` is about THIS PLAYER rather than about every
        player who shares his position. A spec that prices on a False here
        would be publishing a positional constant under a named person's
        photo, which is the failure CLAUDE.md RULE 1 forbids."""
        return has_player_sample(
            current_total=self.current_totals.get(stat),
            current_minutes=self.current_minutes,
            prior_total=self.prior_totals.get(stat),
            prior_minutes=self._prior_minutes(stat))


@dataclass(frozen=True)
class PropSpec:
    stat: str
    lam_fn: Callable[[PropInputs], float | None]
    env: str = "attack"              # 'attack' | 'saves' — which script factor
    positions: tuple = OUTFIELD
    # A set-piece taker sees more of the chances that create this stat.
    set_piece_boost: float = 1.0

    def eligible(self, position: str | None) -> bool:
        return str(position or "").upper() in self.positions


# --------------------------------------------------------------- λ builders

def _counting(stat: str):
    """The standard shape: per-90 rate × minutes × opponent × game script.

    Abstains when we have never observed THIS player doing THIS thing — the
    projection would otherwise be his position's league average wearing his
    name (CLAUDE.md RULE 1)."""
    def build(inp: PropInputs):
        if not inp.rate_is_real(stat):
            return None
        return models.expected_count(inp.rate(stat), inp.minutes_share,
                                     inp.opponent_factor, inp.env_factor)
    return build


def _goals(inp: PropInputs):
    """Goals, plus the designated penalty taker's spot-kick share — a large,
    identifiable slice of chances a blended rate under-attributes."""
    if not inp.rate_is_real("goal"):
        return None
    lam = models.expected_count(inp.rate("goal"), inp.minutes_share,
                                inp.opponent_factor, inp.env_factor)
    return models.penalty_boost(lam, inp.is_penalty_taker,
                                inp.team_context.get("pen_rate_per90"))


def _saves(inp: PropInputs):
    """Saves are not a scoring rate: they are the opponent's shot-on-target
    volume times the share this keeper stops.

    Both halves must be real. Without his own stopped share we would be
    asserting that a named keeper saves the league-typical 70%; without a warm
    opponent table we would be asserting a league-typical workload. With
    neither, the projection contains no information about this match at all —
    so the prop abstains until the table warms (roughly matchday 2 onward)."""
    if inp.save_rate is None or inp.opp_sot_per90 is None:
        return None
    return models.expected_saves(
        opp_sot_per90=inp.opp_sot_per90, save_rate=inp.save_rate,
        minutes_share=inp.minutes_share,
        defensive_env=(inp.team_defensive_env or 1.0) * inp.env_factor)


# ------------------------------------------------------------- the registry
# Order is display order. To add a prop: append a spec (and its stat's
# vocabulary in labels.py + settlement key). Nothing else changes.
SPECS: tuple = (
    PropSpec(stat="shots_on_target", lam_fn=_counting("shots_on_target"),
             set_piece_boost=1.04),
    PropSpec(stat="shots", lam_fn=_counting("shots"), set_piece_boost=1.06),
    PropSpec(stat="goal", lam_fn=_goals),
    PropSpec(stat="assists", lam_fn=_counting("assists"),
             set_piece_boost=1.10),
    PropSpec(stat="saves", lam_fn=_saves, env="saves", positions=(GKP,)),
)

SPEC_BY_STAT = {s.stat: s for s in SPECS}


def spec_for(stat: str) -> PropSpec | None:
    return SPEC_BY_STAT.get(str(stat or ""))
