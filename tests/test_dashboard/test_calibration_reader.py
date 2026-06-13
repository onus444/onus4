"""Calibration reader: rolling Brier window math + leaderboard ordering."""

from dashboard.data import calibration_reader as cr

_N, _M, _MT = "chess", "chess_tournament_winner_v2", "tournament_winner"


def test_model_combos_requires_min_samples(dbs):
    combos = cr.get_model_combos(dbs["memory_path"], min_samples=5)
    assert any(c["niche"] == _N and c["model_name"] == _M for c in combos)
    # Raising the bar above the sample count drops the combo.
    assert cr.get_model_combos(dbs["memory_path"], min_samples=99) == []


def test_model_summary_brier_and_ai(dbs):
    s = cr.get_model_summary(dbs["memory_path"], _N, _M, _MT)
    assert s["samples"] == 6
    assert 0.0 <= s["brier"] <= 1.0
    # ai_adjusted = predicted + 0.02 for every sample, so it moved each one.
    assert s["ai_helped"] + s["ai_hurt"] == 6


def test_rolling_brier_is_cumulative(dbs):
    pts = cr.get_rolling_brier(dbs["memory_path"], _N, _M, _MT, window_days=3650)
    assert pts                                   # at least one daily point
    # Each point is (date, brier, cumulative_n); n is non-decreasing.
    ns = [p[2] for p in pts]
    assert ns == sorted(ns)
    assert pts[-1][2] == 6                        # cumulative count reaches all


def test_calibration_plot_pairs(dbs):
    pairs = cr.get_calibration_plot_data(dbs["memory_path"], _N, _M, _MT)
    assert len(pairs) == 6
    assert all(isinstance(p[0], float) and isinstance(p[1], bool) for p in pairs)


def test_niche_brier_and_sparkline(dbs):
    nb = cr.get_niche_brier(dbs["memory_path"], "chess")
    assert nb["n"] == 6 and nb["brier"] is not None
    assert nb["trend"] in ("improving", "worsening", "flat")
    spark = cr.get_niche_brier_sparkline(dbs["memory_path"], "chess", days=3650)
    assert isinstance(spark, list)


def test_subject_leaderboard_ordering(dbs):
    best = cr.get_subject_calibration_leaderboard(dbs["memory_path"], "chess",
                                                  best=True, limit=10)
    worst = cr.get_subject_calibration_leaderboard(dbs["memory_path"], "chess",
                                                   best=False, limit=10)
    # Best = ascending Brier, worst = descending.
    if len(best) > 1:
        assert best[0]["brier"] <= best[-1]["brier"]
    if len(worst) > 1:
        assert worst[0]["brier"] >= worst[-1]["brier"]
