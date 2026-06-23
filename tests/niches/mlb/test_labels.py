"""MLB label + canonical subject identity."""

from engine.niche_labels import outcome_labels_for_niche
from engine.niche_labels import prop_line_label as engine_prop_line_label
from niches.mlb.labels import (canonical_subjects, learning_subject_key,
                               outcome_labels_from_metadata, prop_line_clear,
                               prop_line_label)


def test_at_least_line_rounds_up_not_truncates():
    # The bug: a 1.5 at-least line must read as the 2+ it clears at, never '1+'.
    assert prop_line_clear(1.5, "at_least") == 2
    assert prop_line_label(1.5, "at_least", "total bases") == "2+ total bases"
    # Whole at-least lines are unchanged.
    assert prop_line_label(1, "at_least", "HR") == "1+ HR"
    # Over lines are quoted at the half-line the book uses.
    assert prop_line_label(5.5, "over", "strikeouts") == "over 5.5 strikeouts"


def test_outcome_labels_use_the_cleared_line():
    # The YES/NO clauses must say 2+, not 1+, for a 1.5 total-bases line.
    labels = outcome_labels_from_metadata({
        "market_type": "player_total_bases", "threshold": 1.5,
        "threshold_mode": "at_least", "subject_player_name": "Aaron Judge"})
    assert "2+ total bases" in labels.yes
    assert "fewer than 2 total bases" in labels.no


def test_engine_passthrough_matches_niche_formatter():
    assert engine_prop_line_label(1.5, "at_least", "total bases") == \
        prop_line_label(1.5, "at_least", "total bases")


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
