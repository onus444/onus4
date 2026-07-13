"""Re-export shim — the market-shrink core moved to ``props_core.market_shrink``
(it was pure and sport-agnostic all along). Every existing import keeps working.
"""

from props_core.market_shrink import (_SHRINK_K, _W_MAX, _W_MIN,  # noqa: F401
                                      _W_UNPROVEN, shrink, side_track,
                                      trust_weight)
