"""MLB binding of the staking core (``props_core.staking``).

``assess`` is pure math and re-exported. ``attach_staking`` binds MLB's context
keys (sport='mlb' → mlb_prop_consensus / mlb_side_track / mlb_* config knobs)
and MLB's training-feature merge, so every existing call site is unchanged.
"""

from props_core.staking import assess  # noqa: F401
from props_core.staking import attach_staking as _attach_staking


def attach_staking(theses, context: dict, config) -> None:
    from niches.mlb.angle_features import merge_staking
    _attach_staking(theses, context, config, sport="mlb",
                    merge_features_fn=merge_staking)
