"""learn_shifts / apply_shift: a bounded, holdout-gated probability correction
from settled angle outcomes."""

from niches.mlb.thesis_calibration import apply_shift, learn_shifts


def _rows(market_type, n, model_prob, event_rate, side="YES"):
    """n settled angles of a type, all priced at model_prob, with `event_rate`
    fraction where the event happened — spread EVENLY so both holdout halves see
    the same rate (so a real miscalibration generalizes out-of-sample)."""
    rows = []
    hits = int(round(n * event_rate))
    prev = 0
    for i in range(n):
        cur = ((i + 1) * hits) // n
        event = 1 if cur > prev else 0
        prev = cur
        outcome = event if side == "YES" else (1 - event)
        rows.append({"market_type": market_type, "side": side,
                     "model_prob": model_prob, "outcome": outcome})
    return rows


def test_learns_correction_for_persistent_miscalibration():
    # Priced at 70% but the event happens only ~45% — a real over-confidence the
    # holdout confirms, so a negative shift is learned.
    shifts = learn_shifts(_rows("player_home_run", 80, 0.70, 0.45))
    assert "player_home_run" in shifts
    assert shifts["player_home_run"] < 0
    # And it's bounded.
    assert shifts["player_home_run"] >= -0.10


def test_no_correction_below_min_sample():
    assert learn_shifts(_rows("player_hits", 10, 0.7, 0.4)) == {}


def test_no_correction_when_well_calibrated():
    # Predicted ~= realized → nothing to fix.
    assert learn_shifts(_rows("player_hits", 80, 0.55, 0.55)) == {}


def test_apply_shift_is_bounded_and_clamped():
    shifts = {"player_hits": -0.08}
    assert abs(apply_shift(0.50, "player_hits", shifts) - 0.42) < 1e-9
    # Clamped into [0.03, 0.97]; unknown type unchanged.
    assert apply_shift(0.01, "player_hits", shifts) == 0.03
    assert apply_shift(0.5, "player_strikeouts", shifts) == 0.5


def test_no_side_inversion_bug():
    # A NO-side angle whose event rarely happens is WELL-served (wins a lot); the
    # learner must recover the EVENT rate, not the win rate, so it sees the event
    # as rare and would lift the probability if priced too low.
    shifts = learn_shifts(_rows("player_home_run", 80, 0.10, 0.30, side="NO"))
    # Priced 10% but event happened 30% → positive shift.
    assert shifts.get("player_home_run", 0) > 0


def test_total_bases_cap_is_wider_than_the_default():
    # The real finding: TB ran ~+18% over-confident, more than the 0.10 default
    # cap could correct. The per-type cap lets the holdout-validated shift close it
    # while home runs stay capped at the conservative 0.10 default.
    tb = learn_shifts(_rows("player_total_bases", 120, 0.44, 0.26))
    hr = learn_shifts(_rows("player_home_run", 120, 0.44, 0.26))
    assert tb["player_total_bases"] < -0.10          # exceeds the default cap
    assert tb["player_total_bases"] >= -0.22         # but bounded by the TB cap
    assert hr["player_home_run"] == -0.10            # HR still clamped at default


def test_large_sample_earns_a_wider_cap():
    # An 8-point persistent gap over 200 settled rows: the default 0.10 cap would
    # hold it, but at scale the bias is proven — the cap widens to 0.18 and the
    # full correction is learned (still holdout-gated).
    shifts = learn_shifts(_rows("player_strikeouts", 200, 0.62, 0.44))
    assert "player_strikeouts" in shifts
    assert -0.19 <= shifts["player_strikeouts"] < -0.10   # beyond the small cap
    # A small sample of the same bias stays inside the conservative cap.
    small = learn_shifts(_rows("player_strikeouts", 80, 0.62, 0.44))
    assert small["player_strikeouts"] >= -0.10
