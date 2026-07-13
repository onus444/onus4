"""Re-export shim — the holdout-gated calibration shift moved to
``props_core.calibration_shift`` (pure over settled rows, sport-agnostic).
Every existing import keeps working.
"""

from props_core.calibration_shift import (_LARGE_SAMPLE,  # noqa: F401
                                          _MAX_SHIFT, _MAX_SHIFT_BY_TYPE,
                                          _MAX_SHIFT_LARGE, _MIN_SAMPLE,
                                          apply_shift, learn_shifts)
