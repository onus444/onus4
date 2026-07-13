"""Basketball bet-type structural priors — what's intrinsically learnable.

Single responsibility: the ``bet_priority`` structural profiles for the
basketball prop types, per league. Axis calls (same axes as MLB's, grounded in
the same 'fewer external actors + denser per-game sample = more learnable'
analysis):

  * points — the densest, most player-owned stat (usage × minutes); every
    possession is a trial. The strikeouts of basketball.
  * pra — even denser sample (three stats sum), but the combo leans on
    teammates (assists need makers, rebounds need misses).
  * rebounds — positioning skill, decent density, but opponent shot profile
    (misses available) is an external actor.
  * threes — player-owned attempt profile, smaller counts (1-4 a night), so a
    thinner per-game sample.
  * assists — the most teammate-dependent count modeled (a pass only becomes
    an assist when someone makes the shot).
"""

from __future__ import annotations

from bet_priority.scoring import StructuralProfile
from niches.basketball.league import LeagueSpec


def structural_profiles(league: LeagueSpec) -> dict:
    """``{market_type: StructuralProfile}`` for one basketball league — handed
    to ``bet_priority.score_bet_types(structural=...)`` so the ranking speaks
    this league's types and never another sport's."""
    mt = league.market_type
    return {
        mt("points"): StructuralProfile(
            single_actor=0.80, data_quality=0.85, opportunity_sample=0.90),
        mt("pra"): StructuralProfile(
            single_actor=0.65, data_quality=0.85, opportunity_sample=0.90),
        mt("rebounds"): StructuralProfile(
            single_actor=0.65, data_quality=0.85, opportunity_sample=0.70),
        mt("threes"): StructuralProfile(
            single_actor=0.75, data_quality=0.85, opportunity_sample=0.45),
        mt("assists"): StructuralProfile(
            single_actor=0.55, data_quality=0.85, opportunity_sample=0.60),
    }
