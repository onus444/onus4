"""Per-subject online learning: EWMA residual orientation, mirror crediting,
sample-weighted bounded application, and the match_winner learn→apply loop."""

from niches.mlb.models.match_winner import MLBMatchWinnerModel
from store.market_memory import MarketMemory
from store.subject_ratings import FULL_TRUST_N, SubjectRatingStore


def _mem():
    return MarketMemory(path=":memory:")


def _team(name):
    return {"team_id": name, "canonical_name": name, "kalshi_short": name}


def test_unseen_subject_is_neutral():
    store = SubjectRatingStore(_mem())
    assert store.get("mlb", "Milwaukee Brewers", "match_winner") == (0.0, 0)
    assert store.subject_shift("mlb", "match_winner", "A", "B") == 0.0


def test_settlement_updates_both_teams_with_mirror_residual():
    store = SubjectRatingStore(_mem())
    # Predicted subject 0.40 to win; subject WON (residual +0.60).
    store.record_settlement("mlb", "match_winner", "MIL", "CLE",
                            predicted_prob=0.40, outcome_yes=True, alpha=0.5)
    r_sub, n_sub = store.get("mlb", "MIL", "match_winner")
    r_opp, n_opp = store.get("mlb", "CLE", "match_winner")
    assert n_sub == 1 and n_opp == 1
    # Subject under-rated → positive rating; opponent the exact mirror.
    assert r_sub > 0 and r_opp < 0
    assert abs(r_sub + r_opp) < 1e-9


def test_ewma_tracks_repeated_residuals():
    store = SubjectRatingStore(_mem())
    for _ in range(5):
        store.record_settlement("mlb", "match_winner", "MIL", "CLE",
                                predicted_prob=0.40, outcome_yes=True, alpha=0.5)
    rating, n = store.get("mlb", "MIL", "match_winner")
    assert n == 5
    # Converging toward the +0.60 residual from below.
    assert 0.4 < rating <= 0.6


def test_shift_is_sample_weighted_and_capped():
    store = SubjectRatingStore(_mem())
    # One huge residual: rating is large but n=1, so weight = 1/FULL_TRUST_N.
    store.record_settlement("mlb", "match_winner", "MIL", "CLE",
                            predicted_prob=0.05, outcome_yes=True, alpha=1.0)
    rating, n = store.get("mlb", "MIL", "match_winner")
    assert n == 1 and rating > 0.9
    shift = store.subject_shift("mlb", "match_winner", "MIL", "CLE", cap=0.05)
    # Thin sample shrinks the nudge well under the cap (rating*1/8 ≈ 0.12 → but
    # opponent mirror doubles it; still clamped to the cap at most).
    assert 0.0 < shift <= 0.05


def test_niches_and_market_types_are_isolated():
    store = SubjectRatingStore(_mem())
    store.record_settlement("mlb", "match_winner", "MIL", "CLE",
                            predicted_prob=0.4, outcome_yes=True, alpha=0.5)
    # Same subject string, different niche / market_type → independent rating.
    assert store.get("cs2", "MIL", "match_winner") == (0.0, 0)
    assert store.get("mlb", "MIL", "series_winner") == (0.0, 0)


def test_match_winner_learn_then_apply_loop():
    mem = _mem()
    model = MLBMatchWinnerModel()
    ctx = {"memory": mem}
    a, b = _team("Milwaukee Brewers"), _team("Cleveland Guardians")
    assert model._subject_shift(a, b, ctx) == 0.0

    # Simulate several settled games where MIL beat the model's expectation.
    for _ in range(FULL_TRUST_N):
        model.update_from_outcome(
            {"quant_prob": 0.45,
             "features": {"subject_team": "Milwaukee Brewers",
                          "opponent_team": "Cleveland Guardians"}},
            outcome_yes=True, context=ctx)

    shift = model._subject_shift(a, b, ctx)
    assert shift > 0           # MIL was under-rated → nudge their win prob up
    assert shift <= model.MAX_SUBJECT_SHIFT

    # And from Cleveland's perspective the learned shift is negative.
    assert model._subject_shift(b, a, ctx) < 0


def test_update_from_outcome_noops_without_memory_or_subjects():
    model = MLBMatchWinnerModel()
    # No memory → silently skips.
    model.update_from_outcome({"quant_prob": 0.5, "features": {}},
                              outcome_yes=True, context={})
    # Memory but no subjects → silently skips (no row written).
    mem = _mem()
    model.update_from_outcome({"quant_prob": 0.5, "features": {}},
                              outcome_yes=True, context={"memory": mem})
    assert SubjectRatingStore(mem).get("mlb", "", "match_winner") == (0.0, 0)
