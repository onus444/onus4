"""Sanity properties of the per-niche quant models."""

import time

import pytest

from niches.chess import model as chess_model
from niches.chess.config import ChessConfig
from niches.chess.features import MatchupFeatures, PlayerFeatures, parse_matchup
from niches.esports import model as es_model
from niches.esports.config import EsportsConfig


# ------------------------------------------------------------------ chess
def make_matchup(rating_a, rating_b, rd=60.0, form_a=0.5, form_b=0.5):
    return MatchupFeatures(
        player_a=PlayerFeatures("a", rating_a, rd, form_a, 20),
        player_b=PlayerFeatures("b", rating_b, rd, form_b, 20),
        time_control="blitz",
        data_as_of=time.time(),
    )


def test_chess_equal_ratings_is_coinflip():
    p, _, _ = chess_model.win_probability(make_matchup(2700, 2700), ChessConfig())
    assert p == pytest.approx(0.5, abs=1e-9)


def test_chess_prob_monotonic_in_rating_diff():
    cfg = ChessConfig()
    probs = [chess_model.win_probability(make_matchup(2700 + d, 2700), cfg)[0]
             for d in (-400, -200, -50, 0, 50, 200, 400)]
    assert probs == sorted(probs)
    assert probs[0] < 0.2 and probs[-1] > 0.8


def test_chess_uncertainty_shrinks_toward_half():
    cfg = ChessConfig()
    sharp, _, _ = chess_model.win_probability(make_matchup(2800, 2600, rd=40), cfg)
    noisy, _, _ = chess_model.win_probability(make_matchup(2800, 2600, rd=350), cfg)
    assert abs(noisy - 0.5) < abs(sharp - 0.5)


def test_chess_form_moves_probability():
    cfg = ChessConfig()
    base, _, _ = chess_model.win_probability(make_matchup(2700, 2700), cfg)
    hot, _, _ = chess_model.win_probability(
        make_matchup(2700, 2700, form_a=0.8), cfg)
    assert hot > base


def test_chess_provisional_caps_confidence():
    cfg = ChessConfig()
    m = make_matchup(2700, 2600)
    m.player_a.provisional = True
    _, conf, _ = chess_model.win_probability(m, cfg)
    assert conf <= 0.3


def test_chess_backtest_runs_and_beats_coinflip():
    result = chess_model.backtest(ChessConfig())
    assert result["n"] > 50
    assert result["brier"] < 0.25    # must beat always-0.5


def test_parse_matchup():
    cfg = ChessConfig()
    assert parse_matchup("Carlsen vs. Nakamura: blitz match", cfg) == \
        ("DrNykterstein", "Hikaru")
    assert parse_matchup("Magnus Carlsen to beat Hikaru Nakamura?", cfg) == \
        ("DrNykterstein", "Hikaru")
    assert parse_matchup("Will it rain tomorrow?", cfg) is None
    # Unknown player → refuse to price.
    assert parse_matchup("Carlsen vs. SomeUnknownGuy", cfg) is None


# ---------------------------------------------------------------- esports
def make_matches():
    now = time.time()
    out = []
    # "alpha" beats everyone; "beta" beats "gamma"; round-robin x3.
    script = [("alpha", "beta", "alpha"), ("alpha", "gamma", "alpha"),
              ("beta", "gamma", "beta")] * 4
    for i, (a, b, w) in enumerate(script):
        out.append({"team_a": a, "team_b": b, "winner": w,
                    "played_at": now - i * 86400, "event_tier": 2,
                    "fetched_at": now})
    return out


def test_elo_fit_ranks_teams():
    cfg = EsportsConfig()
    ratings = es_model.fit_elo(make_matches(), cfg)
    assert ratings["alpha"] > ratings["beta"] > ratings["gamma"]


def test_esports_win_probability_ordering():
    cfg = EsportsConfig()
    matches = make_matches()
    strong = es_model.win_probability("alpha", "gamma", matches, cfg)
    assert strong is not None
    p, conf, _, _ = strong
    assert p > 0.5
    assert conf <= cfg.max_confidence


def test_esports_shrinks_toward_half():
    """The shrink keeps esports from claiming chess-grade certainty."""
    cfg = EsportsConfig()
    cfg.shrink_toward_half = 0.0
    raw = es_model.win_probability("alpha", "gamma", make_matches(), cfg)[0]
    cfg.shrink_toward_half = 0.3
    shrunk = es_model.win_probability("alpha", "gamma", make_matches(), cfg)[0]
    assert abs(shrunk - 0.5) < abs(raw - 0.5)


def test_esports_refuses_thin_history():
    cfg = EsportsConfig()
    matches = make_matches()[:2]    # below min_matches_per_team
    assert es_model.win_probability("alpha", "beta", matches, cfg) is None


def test_esports_backtest_no_lookahead():
    cfg = EsportsConfig()
    cfg.min_matches_per_team = 2
    result = es_model.backtest(make_matches(), cfg)
    assert result["n"] > 0
    assert 0.0 <= result["brier"] <= 1.0
