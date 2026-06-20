"""Bet-type labels + discovery identity/bet-type enrichment."""

from niches.mlb.discovery import MLBDiscovery
from niches.mlb.labels import bet_type_label


def test_bet_type_label_map_and_fallback():
    assert bet_type_label("match_winner") == "Game Winner"
    assert bet_type_label("total_runs") == "Total Runs O/U"
    assert bet_type_label("series_winner") == "Series Winner"
    assert bet_type_label(None) == "Other"
    # An unmapped type degrades to a readable title-case, never empty.
    assert bet_type_label("player_home_run") == "Player Home Run"


def test_discovery_enriches_identity_and_bet_type():
    disc = MLBDiscovery()
    meta = disc.extract_metadata(
        {"ticker": "KXMLBGAME-26JUN15LADNYM-NYM"})
    assert meta["bet_type"] == "Game Winner"
    # Canonical names + ids stamped from the curated crosswalk (no network).
    assert meta["subject_team_name"] == "New York Mets"
    assert meta["subject_team_id"] == 121
    assert meta["home_team_name"] == "New York Mets"
    assert meta["away_team_name"] == "Los Angeles Dodgers"


def test_discovery_enriches_total_runs():
    disc = MLBDiscovery()
    meta = disc.extract_metadata(
        {"ticker": "KXMLBTOTALRUNS-26JUN15LADNYM-8.5"})
    assert meta["bet_type"] == "Total Runs O/U"
    assert meta["threshold"] == 8.5
    assert meta["home_team_name"] == "New York Mets"
