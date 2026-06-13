"""MarketMemory: upsert, settle, prediction tracking, learning extraction,
and cross-market lookup."""

import pytest

from discovery.market_discovery import DiscoveredMarket
from store.market_memory import MarketMemory


@pytest.fixture
def memory():
    mem = MarketMemory(":memory:")
    yield mem
    mem.close()


def _dm(market_id, niche="chess", player_a="Carlsen", tournament="Titled Tuesday",
        series="KXCHESSTT", volume=1000):
    return DiscoveredMarket(
        market_id=market_id,
        event_ticker=series + "-EVT",
        series_ticker=series,
        title=f"Will {player_a} win {tournament}?",
        niche=niche,
        closes_at="2026-06-20T22:00:00Z",
        yes_bid=0.58, yes_ask=0.62, volume=volume,
        category="Chess",
        metadata={"player_a": player_a, "tournament": tournament,
                  "market_type": "tournament_winner"},
    )


# --------------------------------------------------------------- upsert
def test_upsert_and_is_known(memory):
    assert not memory.is_known("M1")
    memory.upsert_market(_dm("M1"))
    assert memory.is_known("M1")
    assert len(memory.get_known_markets("chess")) == 1


def test_upsert_is_idempotent_and_preserves_first_seen(memory):
    memory.upsert_market(_dm("M1", volume=1000))
    first = memory.get_known_markets("chess")[0]["first_seen_at"]
    memory.upsert_market(_dm("M1", volume=5000))  # re-seen with new volume
    rows = memory.get_known_markets("chess")
    assert len(rows) == 1
    assert rows[0]["first_seen_at"] == first
    assert rows[0]["volume_at_discovery"] == 1000   # pinned at first sight
    assert rows[0]["volume_at_close"] == 5000        # tracks latest


def test_get_known_markets_open_vs_settled(memory):
    memory.upsert_market(_dm("M1"))
    memory.upsert_market(_dm("M2"))
    memory.settle_market("M2", outcome_yes=True)
    assert {m["market_id"] for m in memory.get_known_markets("chess")} == {"M1"}
    assert {m["market_id"] for m in
            memory.get_known_markets("chess", settled=True)} == {"M2"}


# ----------------------------------------------------------- predictions
def test_settle_backfills_prediction_correctness(memory):
    memory.upsert_market(_dm("M1"))
    memory.record_prediction("M1", "chess",
                             {"model_prob": 0.7, "ai_adjusted_prob": 0.72,
                              "implied_prob": 0.6, "decision": "BET"})
    memory.record_prediction("M1", "chess",
                             {"model_prob": 0.3, "ai_adjusted_prob": 0.3,
                              "implied_prob": 0.4, "decision": "PASS"})
    memory.settle_market("M1", outcome_yes=True)
    rows = memory._query(
        "SELECT model_prob, outcome_correct FROM market_predictions "
        "ORDER BY id")
    # leaned YES (0.72>=0.5) on a YES outcome → correct; leaned NO → wrong.
    assert rows[0]["outcome_correct"] == 1
    assert rows[1]["outcome_correct"] == 0


def test_get_unsettled_only_returns_predicted_markets(memory):
    memory.upsert_market(_dm("M1"))   # predicted on
    memory.upsert_market(_dm("M2"))   # discovered but never predicted
    memory.record_prediction("M1", "chess", {"model_prob": 0.6})
    unsettled = {m["market_id"] for m in memory.get_unsettled_markets("chess")}
    assert unsettled == {"M1"}
    memory.settle_market("M1", outcome_yes=False)
    assert memory.get_unsettled_markets("chess") == []


# ------------------------------------------------------------- learnings
def test_add_and_get_learning_upserts_in_place(memory):
    memory.add_learning("chess", "player_strength", "Carlsen",
                        "market_underprices", {"delta": 0.2}, 0.8, 10)
    memory.add_learning("chess", "player_strength", "Carlsen",
                        "market_underprices", {"delta": 0.25}, 0.85, 12)
    learnings = memory.get_learnings("chess", subject="Carlsen")
    assert len(learnings) == 1   # updated, not duplicated
    assert learnings[0]["value"]["delta"] == 0.25
    assert learnings[0]["sample_size"] == 12


def test_extract_learnings_player_strength(memory):
    # 6 settled Carlsen markets: implied ~0.6, but he wins 5/6 (underpriced).
    for i in range(6):
        memory.upsert_market(_dm(f"C{i}", player_a="Carlsen"))
        memory.record_prediction(f"C{i}", "chess",
                                 {"model_prob": 0.6, "implied_prob": 0.6})
        memory.settle_market(f"C{i}", outcome_yes=(i < 5))   # 5 wins, 1 loss
    n = memory.extract_and_store_learnings("chess", min_sample=5,
                                           min_confidence=0.6)
    assert n >= 1
    strength = [l for l in memory.get_learnings("chess", "Carlsen")
                if l["learning_type"] == "player_strength"]
    assert strength
    val = strength[0]["value"]
    assert val["avg_true_win_rate"] == pytest.approx(5 / 6, abs=0.01)
    assert val["delta"] > 0    # win rate exceeds implied → underpriced


def test_extract_learnings_respects_min_sample(memory):
    for i in range(3):   # below min_sample of 5
        memory.upsert_market(_dm(f"C{i}", player_a="Nakamura"))
        memory.record_prediction(f"C{i}", "chess",
                                 {"model_prob": 0.6, "implied_prob": 0.6})
        memory.settle_market(f"C{i}", outcome_yes=True)
    assert memory.extract_and_store_learnings("chess", min_sample=5) == 0


# --------------------------------------------------- cross-market lookup
def test_market_history_for_subject(memory):
    memory.upsert_market(_dm("M1", player_a="Carlsen"))
    memory.upsert_market(_dm("M2", player_a="Carlsen"))
    memory.upsert_market(_dm("M3", player_a="Firouzja"))
    memory.settle_market("M1", outcome_yes=True)
    memory.settle_market("M2", outcome_yes=False)
    # M3 unsettled — history is settled-only.
    hist = memory.get_market_history_for_subject("chess", "Carlsen")
    assert {h["market_id"] for h in hist} == {"M1", "M2"}
    assert sum(1 for h in hist if h["outcome_yes"]) == 1


# ------------------------------------------------- recent calibration
def test_recent_calibration_summarizes_settled(memory):
    # 4 settled markets; model leaned YES (0.7) and AI nudged to 0.75.
    for i in range(4):
        memory.upsert_market(_dm(f"C{i}"))
        memory.record_prediction(f"C{i}", "chess",
                                 {"model_prob": 0.7, "ai_adjusted_prob": 0.75,
                                  "implied_prob": 0.6})
        memory.settle_market(f"C{i}", outcome_yes=(i < 3))   # 3 YES, 1 NO
    cal = memory.get_recent_calibration("chess", n=20)
    assert cal["n"] == 4
    assert cal["hit_rate"] == pytest.approx(0.75)   # leaned YES, 3/4 correct
    assert cal["brier"] is not None
    # AI moved toward the outcome on the 3 YES markets, away on the 1 NO.
    assert cal["ai_helped"] == 3
    assert cal["ai_hurt"] == 1


def test_recent_calibration_empty_is_safe(memory):
    cal = memory.get_recent_calibration("chess", n=20)
    assert cal["n"] == 0
    assert cal["brier"] is None


# ------------------------------------------------- AI data request stats
def test_useful_data_patterns_ranking(memory):
    memory.record_ai_data_request("chess", "M1", "lichess", "recent_games",
                                  {}, was_useful=True, delta_prob=0.05)
    memory.record_ai_data_request("chess", "M2", "lichess", "recent_games",
                                  {}, was_useful=True, delta_prob=0.03)
    memory.record_ai_data_request("chess", "M3", "chesscom", "player",
                                  {}, was_useful=False, delta_prob=0.0)
    patterns = memory.get_useful_data_patterns("chess")
    assert patterns[0]["source_name"] == "lichess"
    assert patterns[0]["useful"] == 2
    assert patterns[0]["useful_rate"] == pytest.approx(1.0)
