"""MLB label + canonical subject identity."""

from engine.niche_labels import outcome_labels_for_niche
from niches.mlb.labels import canonical_subjects, learning_subject_key
from niches.mlb.labels import outcome_labels_from_metadata


def test_match_winner_labels_use_canonical_name():
    meta = {"market_type": "match_winner", "subject_team": "COL",
            "opponent_team": "CHC", "team_a": "COL", "team_b": "CHC"}
    labels = outcome_labels_from_metadata(meta)
    assert labels.subject == "COL"
    assert labels.yes == "Colorado Rockies wins"
    assert labels.no == "Colorado Rockies does not win"


def test_learning_subject_key_resolves_to_canonical_name():
    meta = {"team_a": "CHC", "subject_team": "CHC"}
    assert learning_subject_key(meta) == "Chicago Cubs"


def test_canonical_subjects_includes_short_and_full_names():
    meta = {"market_type": "match_winner", "subject_team": "COL",
            "opponent_team": "CHC", "team_a": "COL", "team_b": "CHC"}
    subjects = canonical_subjects(meta)
    assert "COL" in subjects and "Colorado Rockies" in subjects
    assert "CHC" in subjects and "Chicago Cubs" in subjects


def test_engine_router_delegates_mlb_to_labels_module():
    meta = {"market_type": "match_winner", "subject_team": "COL", "team_a": "COL"}
    labels = outcome_labels_for_niche("mlb", meta)
    assert "Colorado Rockies" in labels.yes
