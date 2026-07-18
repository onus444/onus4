"""MLB's model factors reach the shared public evidence shape: internal
per-model stamps alias onto the documented keys, ride the published angle's
evidence_json, and the attribution loop grades them — the same loop basketball
already feeds."""

from niches.mlb.public_factors import stamp_public_factors
from output_feed.evidence import EVIDENCE_FIELDS, feed_evidence
from props_core.attribution import FACTOR_SPECS


def test_internal_stamps_alias_to_public_names_without_overwriting():
    ev = stamp_public_factors({
        "pitcher_factor": 0.92, "platoon_factor": 1.06, "park_factor": 1.04,
        "statcast_tb_factor": 1.08, "pitch_mix_hr_factor": 0.95,
        "umpire_k_factor": 1.03, "opp_factor": 1.02,
        "tb_per_pa": 0.51,                     # non-factor internals untouched
    })
    assert ev["opposing_pitcher_factor"] == 0.92
    assert ev["platoon_factor"] == 1.06
    assert ev["park_factor"] == 1.04
    assert ev["statcast_factor"] == 1.08       # tb spelling → shared concept
    assert ev["pitch_mix_factor"] == 0.95
    assert ev["umpire_factor"] == 1.03
    assert ev["opponent_lineup_factor"] == 1.02
    assert ev["pitcher_factor"] == 0.92        # internal name preserved
    # Absent internals stamp nothing (never faked to neutral).
    assert "usage_factor" not in ev
    assert stamp_public_factors(None) == {}


def test_first_present_spelling_wins_and_public_key_is_never_overwritten():
    ev = stamp_public_factors({"statcast_hits_factor": 1.10,
                               "statcast_k_factor": 1.30,
                               "umpire_factor": 0.99,        # already public
                               "umpire_k_factor": 1.20})
    assert ev["statcast_factor"] == 1.10       # first spelling in the alias list
    assert ev["umpire_factor"] == 0.99         # existing public key wins


def test_aliased_factors_survive_the_public_evidence_contract():
    card = {"evidence": stamp_public_factors({
        "pitcher_factor": 0.92, "park_factor": 1.05,
        "statcast_k_factor": 1.07, "tb_per_pa": 0.51})}
    public = feed_evidence(card)
    assert public["opposing_pitcher_factor"] == 0.92
    assert public["park_factor"] == 1.05
    assert public["statcast_factor"] == 1.07
    assert "tb_per_pa" not in public           # internals stay private
    # Every aliased key is a documented contract field with a unit note.
    for key in ("opposing_pitcher_factor", "platoon_factor", "park_factor",
                "statcast_factor", "pitch_mix_factor", "umpire_factor",
                "opponent_lineup_factor"):
        assert "multiplier" in EVIDENCE_FIELDS[key]


def test_attribution_grades_the_mlb_factors():
    specs = {key for key, _, _ in FACTOR_SPECS}
    assert {"opposing_pitcher_factor", "platoon_factor", "park_factor",
            "statcast_factor", "pitch_mix_factor", "umpire_factor",
            "opponent_lineup_factor"} <= specs
    # And a settled MLB sample produces a factor report row.
    from props_core.attribution import factor_report
    rows = [{"side": "YES", "model_prob": 0.6, "call_hit": 1,
             "evidence": {"opposing_pitcher_factor": 0.9}}] * 10
    rep = factor_report(rows)
    assert rep and rep[0]["key"] == "opposing_pitcher_factor"
    assert rep[0]["label"] == "Opposing pitcher" and rep[0]["n"] == 10


def test_thesis_card_carries_the_public_aliases():
    from niches.mlb.thesis import Thesis
    t = Thesis(game_pk=1, market_type="player_total_bases", side="YES",
               headline="h", model_prob=0.6, baseline=0.5, edge=0.1,
               conviction=0.06, confidence=0.6, player="B", player_id=7,
               opposing_pitcher="A Pitcher", line=1.5,
               threshold_mode="at_least",
               evidence={"pitcher_factor": 0.93, "platoon_factor": 1.05})
    card = t.to_dict()
    assert card["evidence"]["opposing_pitcher_factor"] == 0.93
    assert card["evidence"]["pitcher_factor"] == 0.93
