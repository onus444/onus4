"""MLB binding of the honest-odds display (core: ``props_core.odds_display``).

The odds math and sentence assembly are sport-agnostic; the ONE MLB-specific
ingredient is the side-aware call label, bound here. ``stamp_display`` keeps its
original MLB signature so every existing call site is unchanged.
"""

from props_core.odds_display import (american_str, dec_to_american,  # noqa: F401
                                     prob_to_american, simple_call)
from props_core.odds_display import stamp_display as _stamp_display


def stamp_display(cards: list) -> None:
    from niches.mlb.labels import angle_call_label
    _stamp_display(cards, angle_call_label)
