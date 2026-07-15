"""Marketing copy: one hero opener (hook + a mascot value-prop image), then
text-only replies that lead with a hook, state the clear side-aware pick with a
game line under it, and carry the batch number + hashtags. Receipts mirror it and
match the pick's number."""

from niches.mlb.marketing import copy
from niches.mlb.marketing.brand import theme_for_date


def _angle(**kw):
    a = {"angle_id": 7, "player": "Gerrit Cole", "market_type":
         "player_strikeouts", "side": "OVER", "line_label": "7+ Ks",
         "confidence": 0.74, "away_team": "New York Yankees",
         "home_team": "Toronto Blue Jays"}
    a.update(kw)
    return a


# --------------------------------------------------------------------- opener
def test_opener_hooks_without_a_count_and_carries_the_only_image():
    picks = [_angle(angle_id=1), _angle(angle_id=2, game_pk=99)]
    for p, pk in zip(picks, (10, 99)):
        p["game_pk"] = pk
    out = copy.render_opener(picks, date_ct="2026-07-08")
    # No hard count (the operator may post any subset) — just a hook to the thread.
    assert "👇" in out["x_text"]
    assert "12" not in out["x_text"] and " 2 " not in out["x_text"]
    img = out["image_prompt"]
    assert ("Coco" in img) or ("Matcha" in img)       # an OC mascot
    assert "YOU CAN EXPECT" in img or "EVERY DAY" in img or "DAILY" in img
    assert "Gerrit Cole 7+ Ks" in img                 # one sample angle, not a list


def test_receipts_opener_uses_the_results_tagline():
    out = copy.render_receipts_opener([_angle()], date_ct="2026-07-08")
    img = out["image_prompt"]
    assert ("Coco" in img) or ("Matcha" in img)
    assert "RESULTS" in img or "RECEIPTS" in img or "GRADE" in img


# ---------------------------------------------------------------------- reply
def test_reply_leads_with_hook_has_game_line_and_number():
    out = copy.render_pick(_angle(), date_ct="2026-07-08", index=3, total=12)
    x = out["x_text"]
    assert "image_prompt" not in out                  # replies are text only
    assert not x.startswith("3/12")                   # a hook leads
    assert "Gerrit Cole 7+ Ks" in x                   # the angle, clear
    assert "⚾️ New York Yankees @ Toronto Blue Jays" in x   # game line below it
    assert "3/12" in x and "#MLB" in x                # number + hashtags in tail


def test_reply_carries_the_honest_odds_line_like_the_site():
    a = _angle(calibrated_prob=0.68, fair_american=-213, book_american=-150,
               ev_pct_offered=0.13)
    x = copy.render_pick(a, date_ct="2026-07-08", index=1, total=3)["x_text"]
    assert "we make it 68%" in x
    assert "fair -213" in x and "books -150" in x
    assert "value our side" in x                  # +EV at the offered price


def test_reply_without_pricing_omits_the_odds_line():
    x = copy.render_pick(_angle(), date_ct="2026-07-08", index=1, total=3)["x_text"]
    assert "we make it" not in x                   # unpriced → no fake claim


def test_reply_render_is_deterministic():
    a = copy.render_pick(_angle(), date_ct="2026-07-08", index=1, total=2)
    b = copy.render_pick(_angle(), date_ct="2026-07-08", index=1, total=2)
    assert a == b


def test_replies_vary_across_the_batch():
    hooks = {copy.render_pick(_angle(), date_ct="2026-07-08", index=i,
                              total=6)["x_text"].splitlines()[0]
             for i in range(1, 7)}
    assert len(hooks) >= 3


def test_receipt_reply_matches_number_pick_and_has_game_line():
    result = {"player": "Gerrit Cole", "actual": 8,
              "projected_stat": "strikeouts", "call_hit": 1}
    out = copy.render_receipt(_angle(), result, date_ct="2026-07-08",
                              index=3, total=12)
    assert out["won"] is True
    assert "3/12" in out["x_text"]
    assert "Gerrit Cole 7+ Ks" in out["x_text"] and "8 strikeouts" in out["x_text"]
    assert "⚾️ New York Yankees @ Toronto Blue Jays" in out["x_text"]
    assert "✓" in out["x_text"] and "✗" not in out["x_text"]


def test_receipt_loss_reads_clearly_as_a_miss():
    result = {"player": "Gerrit Cole", "actual": 4,
              "projected_stat": "strikeouts", "call_hit": 0}
    out = copy.render_receipt(_angle(), result, date_ct="2026-07-08",
                              index=3, total=12)
    assert out["won"] is False
    assert "✗" in out["x_text"] and "✓" not in out["x_text"]


# ----------------------------------------------------------------- side (fade)
def _fade_angle():
    return {"angle_id": 9, "player": "Logan Webb",
            "market_type": "player_strikeouts", "side": "NO", "line": 5.5,
            "threshold_mode": "over", "line_label": "over 5.5 K",
            "confidence": 0.66, "away_team": "SF", "home_team": "LAD"}


def test_fade_reply_renders_as_the_under_never_the_over():
    out = copy.render_pick(_fade_angle(), date_ct="2026-07-08", index=1, total=2)
    assert "Logan Webb under 5.5 strikeouts" in out["x_text"]
    assert "over 5.5" not in out["x_text"]


def test_fade_receipt_is_coherent_a_low_actual_is_a_win():
    result = {"player": "Logan Webb", "actual": 2,
              "projected_stat": "strikeouts", "call_hit": 1}
    out = copy.render_receipt(_fade_angle(), result, date_ct="2026-07-08",
                              index=1, total=2)
    assert out["won"] is True
    assert "under 5.5 strikeouts" in out["x_text"]
    assert "over 5.5" not in out["x_text"]
    assert "2 strikeouts" in out["x_text"] and "✓" in out["x_text"]


def test_opener_image_uses_the_days_theme_palette():
    out = copy.render_opener([_angle()], date_ct="2026-07-08")
    assert theme_for_date("2026-07-08")["palette"] in out["image_prompt"]


# ------------------------------------------------------- sport-aware branding
def _wnba_angle(**kw):
    a = {"angle_id": 5, "player": "Arike Ogunbowale",
         "market_type": "wnba_player_points", "side": "OVER",
         "line_label": "over 21.5 points", "confidence": 0.7,
         "away_team": "Dallas Wings", "home_team": "Las Vegas Aces"}
    a.update(kw)
    return a


def test_wnba_opener_says_wnba_never_mlb_in_text_or_image():
    # The exact bug: a WNBA thread's opener + hero image read MLB. Every date
    # renders a WNBA opener with #WNBA and a hoops emoji, no MLB/⚾ anywhere.
    for d in ("2026-07-08", "2026-07-15", "2026-08-01", "2026-08-20"):
        out = copy.render_opener([_wnba_angle()], date_ct=d)
        x, img = out["x_text"], out["image_prompt"]
        assert "MLB" not in x and "⚾" not in x
        assert "WNBA" in x and "#WNBA" in x       # the copy names the sport
        # The hero image's value-prop tagline reads WNBA, not MLB.
        assert "WNBA" in img and "MLB" not in img


def test_wnba_reply_and_receipt_use_hoops_voice_not_baseball():
    for d in ("2026-07-08", "2026-07-15", "2026-08-01"):
        x = copy.render_pick(_wnba_angle(), date_ct=d, index=1, total=3)["x_text"]
        assert "MLB" not in x and "⚾" not in x
        assert "#WNBA" in x and "🏀" in x            # game line + tail are hoops
        result = {"player": "Arike Ogunbowale", "actual": 24,
                  "projected_stat": "points", "call_hit": 1}
        r = copy.render_receipt(_wnba_angle(), result, date_ct=d,
                                index=1, total=3)["x_text"]
        assert "MLB" not in r and "⚾" not in r
