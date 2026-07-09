"""Marketing copy: picks render a numbered, copy-paste tweet + Gemini prompt in
the kawaii-nonsense voice; receipts carry the SAME number and make a win vs a
miss unmistakable."""

from niches.mlb.marketing import copy
from niches.mlb.marketing.brand import SITE_URL, theme_for_date


def _angle():
    return {"angle_id": 7, "player": "Gerrit Cole", "market_type":
            "player_strikeouts", "side": "OVER", "line_label": "7+ Ks",
            "confidence": 0.74}


def test_render_pick_is_numbered_clear_pick_and_nonsense_voice():
    out = copy.render_pick(_angle(), date_ct="2026-07-08", index=3, total=12)
    assert out["x_text"].startswith("3/12 ")          # number leads, for Twitter
    assert "Gerrit Cole 7+ Ks" in out["x_text"]       # the ANGLE is literal/clear
    assert SITE_URL in out["x_text"]                  # still drives to the site
    assert "Gerrit Cole 7+ Ks" in out["image_prompt"]
    assert "bakery" in out["image_prompt"].lower()


def test_pick_render_is_deterministic():
    a = copy.render_pick(_angle(), date_ct="2026-07-08", index=1, total=2)
    b = copy.render_pick(_angle(), date_ct="2026-07-08", index=1, total=2)
    assert a == b


def test_receipt_wins_carry_the_same_number_and_pick():
    result = {"angle_id": 7, "player": "Gerrit Cole", "actual": 8,
              "projected_stat": "strikeouts", "call_hit": 1}
    out = copy.render_receipt(_angle(), result, date_ct="2026-07-08",
                              index=3, total=12)
    assert out["won"] is True
    assert out["x_text"].startswith("3/12 ")          # matches the pick's number
    assert "Gerrit Cole 7+ Ks" in out["x_text"]
    assert "8 strikeouts" in out["x_text"]
    assert "✓" in out["x_text"] and "✗" not in out["x_text"]   # clearly a win


def test_receipt_loss_reads_clearly_as_a_miss():
    result = {"angle_id": 7, "player": "Gerrit Cole", "actual": 4,
              "projected_stat": "strikeouts", "call_hit": 0}
    out = copy.render_receipt(_angle(), result, date_ct="2026-07-08",
                              index=3, total=12)
    assert out["won"] is False
    assert out["x_text"].startswith("3/12 ")
    assert "4 strikeouts" in out["x_text"]
    assert "cashed" not in out["x_text"].lower()
    assert "✗" in out["x_text"]


def _fade_angle():
    # The Logan Webb bug, reproduced: a FADE (side=NO) of the over-5.5-K market.
    # The stored line_label is the side-agnostic market line ("over 5.5 K") — the
    # rendered CALL must read as the under we actually took.
    return {"angle_id": 9, "player": "Logan Webb",
            "market_type": "player_strikeouts", "side": "NO", "line": 5.5,
            "threshold_mode": "over", "line_label": "over 5.5 K",
            "confidence": 0.66}


def test_fade_pick_renders_as_the_under_never_the_over():
    out = copy.render_pick(_fade_angle(), date_ct="2026-07-08", index=1, total=2)
    assert "Logan Webb under 5.5 strikeouts" in out["x_text"]
    assert "over 5.5" not in out["x_text"]
    assert "under 5.5" in out["image_prompt"]     # the image says the real call


def test_fade_receipt_is_coherent_a_low_actual_is_a_win():
    # actual 2 on our UNDER 5.5 call = a WIN, and now the text reads that way:
    # "under 5.5 strikeouts → final: 2 strikeouts ✓" — no contradiction.
    result = {"angle_id": 9, "player": "Logan Webb", "actual": 2,
              "projected_stat": "strikeouts", "call_hit": 1}
    out = copy.render_receipt(_fade_angle(), result, date_ct="2026-07-08",
                              index=1, total=2)
    assert out["won"] is True
    assert "under 5.5 strikeouts" in out["x_text"]
    assert "over 5.5" not in out["x_text"]
    assert "2 strikeouts" in out["x_text"] and "✓" in out["x_text"]


def test_fade_of_an_at_least_line_reads_as_under_the_clear_count():
    angle = {"angle_id": 10, "player": "Big Slugger",
             "market_type": "player_total_bases", "side": "NO", "line": 1.5,
             "threshold_mode": "at_least", "line_label": "2+ total bases",
             "confidence": 0.7}
    out = copy.render_pick(angle, date_ct="2026-07-08", index=1, total=1)
    assert "Big Slugger under 2 total bases" in out["x_text"]
    assert "2+" not in out["x_text"]


def test_pick_and_receipt_share_the_days_image_theme():
    pick = copy.render_pick(_angle(), date_ct="2026-07-08", index=1, total=1)
    result = {"actual": 8, "projected_stat": "strikeouts", "call_hit": 1}
    receipt = copy.render_receipt(_angle(), result, date_ct="2026-07-08",
                                  index=1, total=1)
    palette = theme_for_date("2026-07-08")["palette"]
    assert palette in pick["image_prompt"]
    assert palette in receipt["image_prompt"]
