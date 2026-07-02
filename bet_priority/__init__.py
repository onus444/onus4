"""bet_priority — rank bet TYPES by structural predictability (see README.md).

Not the candidate ranker: this scores what KINDS of bets are intrinsically
learnable (strategic, slate-independent); ``niches/mlb/candidate_ranker``
scores individual priced props for one slate.
"""

from bet_priority.scoring import (DEFAULT_STRUCTURAL, StructuralProfile,
                                  TIER_HIGH, TIER_LOW, TIER_MEDIUM,
                                  predictability_tier, rank_bet_types,
                                  score_bet_types, stamp_predictability)

__all__ = [
    "DEFAULT_STRUCTURAL", "StructuralProfile",
    "TIER_HIGH", "TIER_MEDIUM", "TIER_LOW",
    "predictability_tier", "rank_bet_types", "score_bet_types",
    "stamp_predictability",
]
