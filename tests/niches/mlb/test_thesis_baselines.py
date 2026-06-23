"""learn_baselines: per-type 'typical' rate grounded in settled event rates,
shrunk toward the v1 default by sample size."""

from niches.mlb.thesis_baselines import learn_baselines


def _settled(market_type, n, event_rate, side="YES"):
    """n settled angles, event happening at event_rate (spread evenly)."""
    rows = []
    hits = int(round(n * event_rate))
    prev = 0
    for i in range(n):
        cur = ((i + 1) * hits) // n
        event = 1 if cur > prev else 0
        prev = cur
        outcome = event if side == "YES" else (1 - event)
        rows.append({"market_type": market_type, "side": side,
                     "outcome": outcome})
    return rows


def test_baseline_moves_toward_realized_rate():
    # v1 default 0.40, but the event really happens ~0.30 over a deep sample →
    # the learned baseline lands between, closer to realized.
    rows = _settled("player_total_bases", 200, 0.30)
    out = learn_baselines(rows, {"player_total_bases": 0.40})
    assert 0.30 <= out["player_total_bases"] < 0.40
    # 200 games carry real weight: w = 200/240 ≈ 0.83, so ≈ 0.317.
    assert out["player_total_bases"] == round(0.40 * (40 / 240)
                                              + 0.30 * (200 / 240), 4)


def test_recovers_event_from_fade_side():
    # NO-side angles must still recover the EVENT rate (not the win rate).
    rows = _settled("player_total_bases", 200, 0.30, side="NO")
    out = learn_baselines(rows, {"player_total_bases": 0.40})
    assert 0.30 <= out["player_total_bases"] < 0.40


def test_thin_sample_keeps_default():
    out = learn_baselines(_settled("player_hits", 10, 0.30),
                          {"player_hits": 0.65})
    assert out == {}


def test_unknown_type_without_default_is_skipped():
    out = learn_baselines(_settled("player_hits", 100, 0.5), {})
    assert out == {}
