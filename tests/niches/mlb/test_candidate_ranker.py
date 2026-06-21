"""Soft-spot ranking: the strongest priced props lead; coin-flips and
no-edge props fall away."""

from niches.mlb.candidate_ranker import (
    rank_candidates,
    score_candidate,
    select_candidates,
)


def _prop(**kw):
    p = {"direction": "NO", "model_prob": 0.2, "net_edge": 0.12,
         "confidence": 0.7, "actionable": True, "matched_game_pk": 1}
    p.update(kw)
    return p


def test_no_direction_scores_zero():
    assert score_candidate(_prop(direction=None)) == 0.0


def test_no_positive_edge_scores_zero():
    assert score_candidate(_prop(net_edge=0.0)) == 0.0
    assert score_candidate(_prop(net_edge=-0.05)) == 0.0


def test_missing_model_prob_scores_zero():
    assert score_candidate(_prop(model_prob=None)) == 0.0


def test_strong_mismatch_outscores_coinflip():
    # A decisive, high-edge, confident call beats a near-50/50 thin-edge one.
    strong = _prop(model_prob=0.15, net_edge=0.15, confidence=0.8)
    weak = _prop(model_prob=0.49, net_edge=0.02, confidence=0.4)
    assert score_candidate(strong) > score_candidate(weak)


def test_score_is_bounded():
    s = score_candidate(_prop(model_prob=0.02, net_edge=0.9, confidence=1.0))
    assert 0.0 <= s <= 1.0


def test_rank_orders_strongest_first_and_stamps_score():
    weak = _prop(model_prob=0.49, net_edge=0.02, confidence=0.3)
    strong = _prop(model_prob=0.1, net_edge=0.2, confidence=0.9)
    ranked = rank_candidates([weak, strong])
    assert ranked[0] is strong
    assert "soft_spot_score" in ranked[0] and "soft_spot_score" in ranked[1]
    assert ranked[0]["soft_spot_score"] >= ranked[1]["soft_spot_score"]


def test_select_caps_per_game():
    props = [_prop(model_prob=0.1, net_edge=0.2, confidence=0.9,
                   matched_game_pk=1) for _ in range(5)]
    out = select_candidates(props, max_per_game=2, max_total=10, min_score=0.1)
    assert len(out) == 2


def test_select_caps_total_across_games():
    props = [_prop(model_prob=0.1, net_edge=0.2, confidence=0.9,
                   matched_game_pk=i) for i in range(10)]
    out = select_candidates(props, max_per_game=2, max_total=4, min_score=0.1)
    assert len(out) == 4


def test_select_drops_below_min_score_and_non_actionable():
    good = _prop(model_prob=0.1, net_edge=0.2, confidence=0.9)
    weak = _prop(model_prob=0.49, net_edge=0.01, confidence=0.2)
    scratched = _prop(model_prob=0.1, net_edge=0.2, confidence=0.9,
                      actionable=False)
    out = select_candidates([good, weak, scratched], min_score=0.45)
    assert good in out
    assert weak not in out
    assert scratched not in out
