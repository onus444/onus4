"""The two pure feed modules: output_feed.evidence (curated typed factor object)
and props_core.drivers (the ordered material 'why' chips)."""

from output_feed.evidence import EVIDENCE_FIELDS, feed_evidence
from props_core.drivers import derive_drivers


# ------------------------------------------------------------------ evidence
def test_feed_evidence_pulls_documented_factors_and_omits_absent():
    card = {"steam_move": -0.06, "evidence": {
        "opponent_factor": 1.08, "usage_factor": 1.0, "pace_factor": 1.03,
        "projected_minutes": 29.4, "base_minutes": 31.0,
        "expected_margin": 12.0, "per_minute_rate": 0.5,  # internal, excluded
        "prop_target": "points O/U"}}                     # internal, excluded
    ev = feed_evidence(card)
    assert ev["opponent_factor"] == 1.08 and ev["pace_factor"] == 1.03
    assert ev["steam_move"] == -0.06                      # top-level card field
    assert ev["projected_minutes"] == 29.4
    # Internal-only keys never leak into the public object.
    assert "per_minute_rate" not in ev and "prop_target" not in ev
    # usage_factor 1.0 is still a documented field (present) — neutral, not absent.
    assert ev["usage_factor"] == 1.0


def test_feed_evidence_is_empty_and_safe_on_a_bare_card():
    assert feed_evidence(None) == {}
    assert feed_evidence({}) == {}
    assert "opponent_factor" in EVIDENCE_FIELDS       # the doc exists


# ------------------------------------------------------------------- drivers
def test_drivers_are_ordered_material_and_side_aware():
    ev = {"opponent_factor": 1.10, "rest_factor": 0.97, "usage_factor": 1.0,
          "pace_factor": 1.005}                       # pace too small → dropped
    # A YES (over) call: the +10% matchup pushes FOR us; the rest cut pushes
    # AGAINST (less production than neutral).
    yes = derive_drivers(ev, side="YES")
    assert [d["key"] for d in yes] == ["opponent_matchup", "rest"]  # material, sorted
    assert yes[0]["direction"] == "for" and yes[0]["magnitude"] == 0.10
    assert yes[1]["direction"] == "against"
    assert all({"key", "label", "detail", "direction", "magnitude"} <= d.keys()
               for d in yes)
    # The SAME factors on a NO (under) call flip direction.
    no = derive_drivers(ev, side="NO")
    assert no[0]["direction"] == "against"            # a matchup lift hurts an under


def test_drivers_cap_at_three_most_material():
    ev = {"opponent_factor": 1.12, "usage_factor": 1.15, "pace_factor": 1.06,
          "rest_factor": 0.95, "venue_factor": 1.04}
    out = derive_drivers(ev, side="YES")
    assert len(out) == 3
    assert [d["magnitude"] for d in out] == sorted(
        (d["magnitude"] for d in out), reverse=True)   # most material first


def test_neutral_angle_yields_no_chips():
    assert derive_drivers({"opponent_factor": 1.0, "pace_factor": 1.005,
                           "rest_factor": 1.0}, side="YES") == []
    assert derive_drivers(None) == []


def test_steam_and_margin_are_context_chips():
    yes = derive_drivers({"steam_move": -0.08, "expected_margin": 14.0},
                         side="YES")
    keys = {d["key"] for d in yes}
    assert "steam" in keys and "game_script" in keys
    steam = next(d for d in yes if d["key"] == "steam")
    assert steam["direction"] == "against"            # moved against our side
    # A small steam move under threshold isn't a chip.
    assert derive_drivers({"steam_move": -0.01}, side="YES") == []
