"""MLB prop validation stamps — all flag branches (#prior-work-audit)."""

from niches.mlb.validation import build_validation_patch


class _Slate:
    def __init__(self, state="pregame"):
        self._state = state

    def game_state(self, game):
        return self._state


def _full_batter_meta():
    return {
        "market_type": "player_home_run",
        "matched_game_pk": 777,
        "subject_player_id": 592450,
        "subject_player_team_id": 147,
        "home_team_id": 147, "away_team_id": 121,
        "game_datetime": "2026-06-20T17:05:00Z",
        "lineup_confirmed": True,
        "expected_pa": 4.5,
        "lineup_fingerprint": "home:1-2-3",
        "platoon_factor": 1.06,
        "rolling_hr_rate": 0.05,
        "statcast_hr_factor": 1.1,
        "home_plate_umpire": "Dan Bellino",
        "expected_ip": None,
    }


def test_clean_batter_validation_ok():
    meta = _full_batter_meta()
    # Add the layers the batter critical-set wants so enrichment isn't thin.
    meta["expected_ip"] = 0  # presence of workload via expected_ip is None-guard
    patch = build_validation_patch({"game_id": 777}, meta, _Slate("pregame"))
    # workload missing for a batter is fine; only lineup/platoon/rolling/statcast/
    # umpire matter — all present here.
    assert "thin_enrichment:lineup" not in patch["validation_flags"]
    assert patch["matched_game_pk"] == 777
    assert patch["home_team_id"] == 147
    assert patch["away_team_id"] == 121
    assert patch["game_datetime"] == "2026-06-20T17:05:00Z"


def test_total_bases_fully_enriched_is_not_thin():
    # A TB angle with its real layers (lineup, platoon, rolling_tb, statcast_tb)
    # must not be flagged thin — and must NOT demand umpire/workload (pitcher
    # signals). This is the wishlist-honesty fix.
    meta = {
        "market_type": "player_total_bases",
        "matched_game_pk": 777, "subject_player_id": 592450,
        "subject_player_team_id": 147, "home_team_id": 147, "away_team_id": 121,
        "lineup_confirmed": True, "expected_pa": 4.1,
        "platoon_factor": 1.06, "rolling_tb_rate": 0.55,
        "statcast_tb_factor": 1.12,
        # no umpire, no workload — both irrelevant to a batter.
    }
    patch = build_validation_patch({"game_id": 777}, meta, _Slate("pregame"))
    assert not any(f.startswith("thin_enrichment")
                   for f in patch["validation_flags"])


def test_flags_no_matched_game():
    patch = build_validation_patch(None, {"market_type": "player_hits"},
                                   _Slate())
    assert "no_matched_game" in patch["validation_flags"]
    assert patch["validation_ok"] is False


def test_flags_unresolved_player_id():
    meta = {"market_type": "player_hits", "matched_game_pk": 1}
    patch = build_validation_patch({"game_id": 1}, meta, _Slate())
    assert "unresolved_player_id" in patch["validation_flags"]


def test_flags_scratched():
    meta = {"market_type": "player_hits", "matched_game_pk": 1,
            "subject_player_id": 5, "player_scratched": True,
            "scratch_reason": "not_in_confirmed_lineup"}
    patch = build_validation_patch({"game_id": 1}, meta, _Slate())
    assert any(f.startswith("scratched:") for f in patch["validation_flags"])


def test_flags_lineup_not_confirmed_for_batter():
    meta = {"market_type": "player_home_run", "matched_game_pk": 1,
            "subject_player_id": 5, "lineup_confirmed": False}
    patch = build_validation_patch({"game_id": 1}, meta, _Slate())
    assert "lineup_not_confirmed" in patch["validation_flags"]


def test_flags_lineup_missing_pa():
    meta = {"market_type": "player_hits", "matched_game_pk": 1,
            "subject_player_id": 5, "lineup_confirmed": True}
    patch = build_validation_patch({"game_id": 1}, meta, _Slate())
    assert "lineup_missing_pa" in patch["validation_flags"]


def test_flags_pitcher_not_listed_starter():
    meta = {"market_type": "player_strikeouts", "matched_game_pk": 1,
            "subject_player_id": 5, "lineup_confirmed": True,
            "player_scratched": True}
    patch = build_validation_patch({"game_id": 1}, meta, _Slate())
    assert "pitcher_not_listed_starter" in patch["validation_flags"]


def test_flags_game_not_actionable():
    meta = {"market_type": "player_hits", "matched_game_pk": 1,
            "subject_player_id": 5, "lineup_confirmed": True, "expected_pa": 4.1}
    patch = build_validation_patch({"game_id": 1}, meta, _Slate("final"))
    assert "game_not_actionable:final" in patch["validation_flags"]


def test_flags_thin_enrichment():
    meta = {"market_type": "player_strikeouts", "matched_game_pk": 1,
            "subject_player_id": 5}
    patch = build_validation_patch({"game_id": 1}, meta, _Slate())
    assert any(f.startswith("thin_enrichment:") for f in
               patch["validation_flags"])


def test_pitcher_critical_set_excludes_lineup():
    # A pitcher prop with workload/rolling/statcast/umpire present is not thin
    # even though it has no batter 'lineup' layer.
    meta = {"market_type": "player_strikeouts", "matched_game_pk": 1,
            "subject_player_id": 5,
            "expected_ip": 6.0, "rolling_k9": 9.1,
            "statcast_k_factor": 1.1, "home_plate_umpire": "Dan Bellino"}
    patch = build_validation_patch({"game_id": 1}, meta, _Slate())
    assert not any(f.startswith("thin_enrichment") for f in
                   patch["validation_flags"])
    assert patch["validation_ok"] is True
