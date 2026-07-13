"""MLB binding of the pick'em grade (core: ``props_core.pickem_grade``).

The tiers and call text are sport-agnostic; the ONE MLB-specific ingredient is
the side-aware call label, bound here from the labels module. ``stamp_pickem``
keeps its original MLB signature so every existing call site is unchanged.
"""

from props_core.pickem_grade import (TIER_GOOD, TIER_SKIP,  # noqa: F401
                                     TIER_THIN, TIER_TOP, pickem_call,
                                     pickem_tier)
from props_core.pickem_grade import stamp_pickem as _stamp_pickem


def stamp_pickem(cards: list, track: dict | None) -> None:
    from niches.mlb.labels import angle_call_label
    _stamp_pickem(cards, track, angle_call_label)
