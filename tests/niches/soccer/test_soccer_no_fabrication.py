"""CLAUDE.md RULE 1, enforced: a baseline is a shrink target, never a
substitute.

The failure this file exists to prevent, in one sentence: before it, Erling
Haaland and a fringe substitute forward were both projected at exactly 2.30
shots per 90 — the FWD positional constant — and that number was published
under each man's name with a confidence score attached. A projection that is
really a statement about a job title must abstain instead.
"""

import pytest

from niches.soccer.priors import (BASELINE_ONLY, baseline_rate, blended_rate,
                                  has_player_sample, rate_source)
from niches.soccer.prop_specs import PropInputs, spec_for
from niches.soccer.rate_coverage import blind_stats, coverage, summarize


# ------------------------------------------------------- knowing what we know

def test_rate_source_names_where_the_number_actually_came_from():
    # His own minutes this season.
    assert rate_source(current_total=8, current_minutes=900) == "current"
    # Only last season's.
    assert rate_source(prior_total=25, prior_minutes=2953) == "prior"
    # Nobody's — this is the positional constant.
    assert rate_source() == BASELINE_ONLY
    # A cameo is noise, not a sample: under 45 minutes doesn't count.
    assert rate_source(current_total=1, current_minutes=20) == BASELINE_ONLY


def test_a_real_zero_is_a_sample_and_a_missing_value_is_not():
    """RULE 1 corollary 4. A striker with 0 goals in 2000 minutes is a FACT
    about him; a striker we have no shot data for is a gap. Truthiness would
    collapse the two."""
    assert has_player_sample(prior_total=0, prior_minutes=2000) is True
    assert has_player_sample(prior_total=None, prior_minutes=2000) is False


def test_the_baseline_still_works_as_a_shrink_target():
    """The rule bans the baseline as a SUBSTITUTE, not as a shrink target —
    a thin real sample blended toward the positional prior is honest, and
    still lands between the two."""
    base = baseline_rate("shots", "FWD")
    thin = blended_rate("shots", "FWD", prior_total=12, prior_minutes=180)
    assert base < thin < 12 * 90 / 180
    assert has_player_sample(prior_total=12, prior_minutes=180) is True


# --------------------------------------------------------------- the abstain

@pytest.mark.parametrize("stat", ["shots", "shots_on_target", "assists",
                                  "goal"])
def test_every_counting_prop_abstains_without_a_player_sample(stat):
    spec = spec_for(stat)
    blind = PropInputs(position="FWD", minutes_share=1.0)
    assert spec.lam_fn(blind) is None, \
        f"{stat} priced a positional constant as if it were a player"
    # …and prices normally the moment there is a real sample.
    seen = PropInputs(position="FWD", minutes_share=1.0,
                      prior_totals={stat: 20.0}, prior_minutes=2700.0)
    assert spec.lam_fn(seen) is not None


def test_two_different_forwards_no_longer_get_the_same_number():
    """The heart of it. With real samples they diverge; with no samples
    NEITHER is priced, rather than both being priced identically."""
    elite = PropInputs(position="FWD", minutes_share=1.0,
                       prior_totals={"shots": 130.0}, prior_minutes=2953.0)
    fringe = PropInputs(position="FWD", minutes_share=1.0,
                        prior_totals={"shots": 14.0}, prior_minutes=900.0)
    shots = spec_for("shots")
    assert shots.lam_fn(elite) > shots.lam_fn(fringe)
    # Strip the evidence from both and the model declines to guess.
    for p in (elite, fringe):
        assert shots.lam_fn(PropInputs(position=p.position,
                                       minutes_share=1.0)) is None


def test_the_rate_still_returns_a_number_so_callers_must_ask_first():
    """``rate()`` deliberately always returns something usable — that is what
    makes it safe to call and dangerous to trust. ``rate_is_real`` is the
    question a spec has to ask, and this pins the difference."""
    blind = PropInputs(position="FWD", minutes_share=1.0)
    assert blind.rate("shots") == baseline_rate("shots", "FWD")
    assert blind.rate_is_real("shots") is False
    assert blind.rate_source("shots") == BASELINE_ONLY


# -------------------------------------------------------------- the counting

def test_coverage_counts_what_the_model_is_blind_on():
    """RULE 1 corollary 3: a degradation nobody can see is indistinguishable
    from a bug. An abstaining prop leaves no trace on the board, so the
    blindness has to be counted somewhere."""
    squad = [
        {"prior_totals": {"goal": 20.0}, "prior_minutes": 2700.0},   # goal only
        {"prior_totals": {"goal": 4.0, "shots": 30.0},
         "prior_minutes": 1800.0},                                   # both
        {"prior_totals": {}, "prior_minutes": None},                 # nothing
    ]
    rep = coverage(squad)
    assert rep["goal"] == {"real": 2, "baseline_only": 1,
                           "rate": round(2 / 3, 4),
                           "sources": {"current": 0, "prior": 2,
                                       BASELINE_ONLY: 1}}
    assert rep["shots"]["real"] == 1
    # Nothing anywhere has assists → named as a blind spot.
    assert "assists" in blind_stats(rep)
    assert "goal" not in blind_stats(rep)


def test_coverage_folds_across_a_whole_slate():
    one = coverage([{"prior_totals": {"goal": 5.0}, "prior_minutes": 900.0}])
    two = coverage([{"prior_totals": {}, "prior_minutes": None}])
    both = summarize([one, two])
    assert both["goal"]["real"] == 1 and both["goal"]["baseline_only"] == 1
    assert both["goal"]["rate"] == 0.5
    # Empty in, empty out — never a fabricated 100%.
    assert summarize([]) == {} and coverage([])["goal"]["rate"] is None
