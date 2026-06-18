"""Outcome-label semantics: a niche names what YES/NO mean for its markets.

This is the single source of truth the Discord/dashboard renderers consume, so
the contract is tested here rather than in the renderers.
"""

from engine.outcome_labels import default_outcome_labels
from niches.mlb.niche import MLBNiche


def test_default_labels_name_the_yes_subject():
    labels = default_outcome_labels("COL")
    assert labels.subject == "COL"
    assert labels.yes == "COL wins"
    assert labels.no == "COL does not win"
    assert labels.for_direction("NO") == "COL does not win"
    assert labels.for_outcome(True) == "COL wins"


def test_default_labels_fall_back_to_bare_yes_no():
    labels = default_outcome_labels(None)
    assert labels.subject is None
    assert labels.yes == "YES" and labels.no == "NO"


def test_mlb_match_winner_uses_canonical_team_name(config):
    niche = MLBNiche(config)
    # The -COL ticker means YES = Colorado wins (subject_team=COL).
    meta = {"market_type": "match_winner", "subject_team": "COL",
            "opponent_team": "CHC", "team_a": "COL", "team_b": "CHC"}
    labels = niche.outcome_labels_from_metadata(meta)
    assert labels.subject == "COL"
    assert labels.yes == "Colorado Rockies wins"
    assert labels.no == "Colorado Rockies does not win"


def test_mlb_series_winner_uses_series_verb(config):
    niche = MLBNiche(config)
    meta = {"market_type": "series_winner", "subject_team": "NYY",
            "team_a": "NYY", "team_b": "BOS"}
    labels = niche.outcome_labels_from_metadata(meta)
    assert labels.yes == "New York Yankees wins the series"


def test_mlb_total_runs_is_over_under_not_a_team(config):
    niche = MLBNiche(config)
    meta = {"market_type": "total_runs", "threshold": 8.5,
            "team_a": "COL", "team_b": "CHC"}
    labels = niche.outcome_labels_from_metadata(meta)
    assert "over 8.5" in labels.yes
    assert "under 8.5" in labels.no


def test_mlb_canonical_subjects_stores_both_short_and_canonical(config):
    """Memory must cross-reference 'CHC' and 'Chicago Cubs' as the same team."""
    niche = MLBNiche(config)
    meta = {"market_type": "match_winner", "subject_team": "COL",
            "opponent_team": "CHC", "team_a": "COL", "team_b": "CHC"}
    subjects = niche.canonical_subjects(meta)
    assert "COL" in subjects and "Colorado Rockies" in subjects
    assert "CHC" in subjects and "Chicago Cubs" in subjects


def test_mlb_canonical_subjects_empty_for_total_runs(config):
    niche = MLBNiche(config)
    meta = {"market_type": "total_runs", "team_a": "COL", "team_b": "CHC"}
    assert niche.canonical_subjects(meta) == []
