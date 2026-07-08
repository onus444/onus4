"""Marketing copy: picks render a copy-paste tweet + Gemini prompt; receipts read
as the SAME pick and make a win vs a miss unmistakable, in voice."""

from niches.mlb.marketing import copy
from niches.mlb.marketing.brand import SITE_URL


def _angle():
    return {"angle_id": 7, "player": "Gerrit Cole", "market_type":
            "player_strikeouts", "side": "OVER", "line_label": "7+ Ks",
            "confidence": 0.74, "reasons": ["elite whiff rate vs a K-prone lineup"]}


def test_render_pick_has_the_pick_the_hook_and_the_cta():
    out = copy.render_pick(_angle(), date_ct="2026-07-08")
    assert "Gerrit Cole 7+ Ks" in out["x_text"]
    assert "whiff" in out["x_text"].lower()
    assert SITE_URL in out["x_text"]
    # The Gemini prompt is present and names the pick for the overlay text.
    assert "Gerrit Cole 7+ Ks" in out["image_prompt"]
    assert "bakery" in out["image_prompt"].lower()


def test_pick_render_is_deterministic():
    a = copy.render_pick(_angle(), date_ct="2026-07-08")
    b = copy.render_pick(_angle(), date_ct="2026-07-08")
    assert a == b


def test_receipt_win_is_clear_and_names_the_same_pick():
    result = {"angle_id": 7, "player": "Gerrit Cole", "actual": 8,
              "projected_stat": "strikeouts", "call_hit": 1}
    out = copy.render_receipt(_angle(), result, date_ct="2026-07-08")
    assert out["won"] is True
    assert "Gerrit Cole 7+ Ks" in out["x_text"]      # same pick, unmistakable
    assert "8 strikeouts" in out["x_text"]
    assert "cashed" in out["x_text"].lower()


def test_receipt_loss_reads_clearly_as_a_miss():
    result = {"angle_id": 7, "player": "Gerrit Cole", "actual": 4,
              "projected_stat": "strikeouts", "call_hit": 0}
    out = copy.render_receipt(_angle(), result, date_ct="2026-07-08")
    assert out["won"] is False
    assert "Gerrit Cole 7+ Ks" in out["x_text"]
    assert "4 strikeouts" in out["x_text"]
    # A miss must not read as a win.
    assert "cashed" not in out["x_text"].lower()
    assert "✗" in out["x_text"]


def test_pick_and_receipt_share_the_days_image_theme():
    # Same date → same palette in both prompts (a day's look is consistent).
    pick = copy.render_pick(_angle(), date_ct="2026-07-08")
    result = {"angle_id": 7, "player": "Gerrit Cole", "actual": 8,
              "projected_stat": "strikeouts", "call_hit": 1}
    receipt = copy.render_receipt(_angle(), result, date_ct="2026-07-08")
    # The palette clause is shared; only the 'kind' differs.
    from niches.mlb.marketing.brand import theme_for_date
    palette = theme_for_date("2026-07-08")["palette"]
    assert palette in pick["image_prompt"]
    assert palette in receipt["image_prompt"]
