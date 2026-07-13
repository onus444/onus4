"""props_core layering guard: the sport-agnostic core must never import from
niches/ — sport specifics are parameters, not imports. This is the rule that
makes a new sport a reuse instead of a copy."""

import pathlib


def test_props_core_never_imports_a_niche():
    root = pathlib.Path(__file__).resolve().parents[1] / "props_core"
    offenders = []
    for py in root.glob("*.py"):
        src = py.read_text()
        if "from niches" in src or "import niches" in src:
            offenders.append(py.name)
    assert offenders == []


def test_core_modules_import_cleanly_and_shims_reexport():
    # The core stands alone…
    from props_core import (angle_grade, calibration_shift, lines,  # noqa: F401
                            market_shrink, odds_display, outcomes,
                            pickem_grade, poisson, receipts, staking)
    # …and every historical MLB import path still resolves to the same logic.
    from niches.mlb.angle_grade import grade_angle
    from niches.mlb.market_shrink import trust_weight
    from niches.mlb.models.poisson import poisson_over
    from niches.mlb.staking import assess
    from niches.mlb.thesis_calibration import apply_shift
    from niches.mlb.thesis_outcomes import event_occurred, thesis_won
    from props_core.angle_grade import grade_angle as core_grade
    assert grade_angle is core_grade
    assert callable(trust_weight) and callable(poisson_over)
    assert callable(assess) and callable(apply_shift)
    assert callable(event_occurred) and callable(thesis_won)
