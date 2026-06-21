"""Sprint 11 Part A: the startup ritual end-to-end (with stub collaborators).

The ritual is built with injected closures so it can be exercised without the
whole orchestrator — all five steps run, each step's error is contained, the
record is persisted, and the total duration is capped.
"""

import pytest

from config.global_config import GlobalConfig
from core.startup_ritual import StartupRitual
from discovery.market_discovery import DiscoveredMarket
from discovery.market_prioritizer import ScoredMarket
from engine.decision_maker import DecisionMaker
from niches.base import MarketType
from store.market_memory import MarketMemory


@pytest.fixture
def memory(tmp_path):
    mem = MarketMemory(str(tmp_path / "mem.sqlite"))
    yield mem
    mem.close()


@pytest.fixture
def config():
    cfg = GlobalConfig()
    cfg.ai_enabled = False
    cfg.enabled_niches = ["chess", "cs2", "mlb"]
    cfg.enable_chess = True
    # These steps are OFF by default in production (startup is a cheap wake-up),
    # but this suite exercises their mechanics, so enable them here.
    cfg.startup_force_decisions = True
    cfg.startup_audit_prime = True
    return cfg


def _follow(memory, market_id="KX-1", niche="chess"):
    memory.upsert_market(DiscoveredMarket(
        market_id=market_id, event_ticker="E", series_ticker="KXCHESS",
        title="A vs B", niche=niche,
        metadata={"player_a": "A", "market_type": "match_winner"}))
    memory.mark_following(market_id, niche, "followed")


def _build(memory, config, *, census=None, health=None, pool=None,
           predict=None, audit=None, settle=None, niches=None, progress=None):
    return StartupRitual(
        memory=memory, decision_maker=DecisionMaker(memory, config),
        niches=niches if niches is not None else {"chess": object()},
        config=config,
        census_fn=census or (lambda: {"niches": ["chess"], "data_sources": []}),
        health_fn=health or (lambda: {}),
        pool_fn=pool or (lambda n: []),
        predict_view_fn=predict or (lambda row, niche: None),
        audit_prime_fn=audit or (lambda: {"status": "queued"}),
        settle_fn=settle or (lambda: {"settled": 0}),
        progress_fn=progress)


def test_all_five_steps_run_and_record_persisted(memory, config):
    _follow(memory, "KX-1")
    pool = [ScoredMarket("KX-1", 0.6, MarketType.HEAD_TO_HEAD)]
    view = {"market_id": "KX-1", "niche": "chess", "probability": 0.62,
            "confidence": 0.3}
    ritual = _build(memory, config,
                    census=lambda: {"niches": ["chess"], "data_sources": ["x"],
                                    "models_by_niche": {"chess": ["m"]}},
                    pool=lambda n: pool,
                    predict=lambda row, niche: view)
    record = ritual.run()

    assert record.startup_id is not None
    assert record.step_1_capabilities.get("summary")
    assert record.step_2_data_sources == {}
    assert record.step_5_audit_prime == {"status": "queued"}
    # The followed market got a startup decision.
    made = record.step_4_decisions["decisions_made"]
    assert [d["market_id"] for d in made] == ["KX-1"]
    # Persisted and retrievable.
    saved = memory.get_latest_startup_audit()
    assert saved["startup_id"] == record.startup_id
    assert saved["step_4_decisions"]["decisions_made"][0]["market_id"] == "KX-1"
    # The decision itself carries origin='startup_ritual'.
    decision = memory.get_latest_decision("KX-1")
    assert decision["origin"] == "startup_ritual"


def test_disabled_niche_gets_no_startup_decisions(memory, config):
    """A niche toggled off in niche_status is fully inert in step 4: its stale
    followed list produces no decisions and no predict/AI pass (so it can't burn
    the startup LLM budget before enabled niches are reached)."""
    _follow(memory, "KXCS2-1", niche="cs2")     # disabled niche, has a follow
    _follow(memory, "KXMLB-1", niche="mlb")     # enabled niche
    memory.set_niche_enabled("cs2", False, reason="niche disabled for live scans")
    # Isolate step 4: skip the step-3 reassessment that would unfollow markets
    # absent from the (empty) priority pool.
    config.rotation_enabled = False

    predicted = []

    def _predict(row, niche):
        predicted.append(row.get("market_id"))
        return {"market_id": row.get("market_id"), "niche": "mlb",
                "probability": 0.6, "confidence": 0.3}

    ritual = _build(memory, config, niches={"cs2": object(), "mlb": object()},
                    predict=_predict)
    record = ritual.run()

    made = {d["market_id"] for d in record.step_4_decisions["decisions_made"]}
    assert made == {"KXMLB-1"}                   # only the enabled niche decided
    assert predicted == ["KXMLB-1"]              # cs2 never even hit predict_view


def test_step_error_is_contained(memory, config):
    """A step that raises is logged and recorded, but later steps still run."""
    def boom():
        raise RuntimeError("health probe exploded")

    ritual = _build(memory, config, health=boom)
    record = ritual.run()
    assert "error" in record.step_2_data_sources
    # Step 5 still ran despite step 2 blowing up.
    assert record.step_5_audit_prime == {"status": "queued"}
    assert record.completed_at is not None


def test_duration_is_recorded_and_capped(memory, config):
    config.startup_max_duration_seconds = 0     # cap immediately
    ritual = _build(memory, config)
    record = ritual.run()
    assert isinstance(record.duration_seconds, float)
    # With a 0s cap the ritual stops before step 1 and notes it.
    assert "capped" in (record.notes or "")
    assert record.step_1_capabilities == {}


def test_progress_fn_reports_steps_and_per_market_decisions(memory, config):
    """The ritual announces each step, and during the long step-4 decision burst
    it emits 'done/total' progress per market — what drives the home hero's
    'startup ritual (14/25)' indicator. A null progress_fn is a no-op."""
    _follow(memory, "KX-1")
    _follow(memory, "KX-2")
    pool = [ScoredMarket("KX-1", 0.6, MarketType.HEAD_TO_HEAD),
            ScoredMarket("KX-2", 0.6, MarketType.HEAD_TO_HEAD)]
    view = {"market_id": "KX-1", "niche": "chess", "probability": 0.62,
            "confidence": 0.3}
    updates: list = []
    ritual = _build(memory, config,
                    pool=lambda n: pool,
                    predict=lambda row, niche: {**view,
                                                "market_id": row["market_id"]},
                    progress=updates.append)
    ritual.run()

    steps = [u.get("step") for u in updates]
    assert "capability census" in steps
    assert "reconcile resolved markets" in steps
    assert "definitive decisions" in steps
    # Per-market progress reached the final market with a consistent total.
    decision_updates = [u for u in updates if u.get("step") == "definitive decisions"
                        and u.get("total")]
    assert decision_updates, "expected per-market decision progress"
    assert decision_updates[-1]["done"] == decision_updates[-1]["total"] == 2


def test_null_progress_fn_is_a_noop(memory, config):
    _follow(memory, "KX-1")
    ritual = _build(memory, config,
                    pool=lambda n: [ScoredMarket("KX-1", 0.6,
                                                 MarketType.HEAD_TO_HEAD)],
                    predict=lambda row, niche: None)
    # Default progress_fn is None — run must not raise.
    assert ritual.run().completed_at is not None


def test_reporter_receives_startup_audit(memory, config):
    sent = {}

    class _Rep:
        def emit_startup_audit(self, record):
            sent["record"] = record

    ritual = _build(memory, config)
    ritual.reporter = _Rep()
    record = ritual.run()
    assert sent["record"] is record


def test_settlement_runs_before_decisions(memory, config):
    """settle_fn must run before predict_view_fn so resolved markets are
    reconciled before we commit startup decisions."""
    _follow(memory, "KX-1")
    order: list[str] = []

    def _settle():
        order.append("settle")
        return {"settled": 0}

    def _predict(row, niche):
        order.append("predict")
        return {"market_id": row["market_id"], "niche": "chess",
                "probability": 0.62, "confidence": 0.3}

    ritual = _build(memory, config,
                    pool=lambda n: [ScoredMarket("KX-1", 0.6,
                                                 MarketType.HEAD_TO_HEAD)],
                    settle=_settle, predict=_predict)
    ritual.run()
    assert order.index("settle") < order.index("predict")


def test_settle_at_startup_unfollows_before_decisions(memory, config, tmp_path):
    """Integration: settle_fn reconciles a finalized market so step 4 never
    prices it (settle_market unfollows + marks settled)."""
    from core.settlement_poller import SettlementPoller
    from store.ledger import Ledger
    from tests.test_settlement_poller import FakeReporter, StubCatalog

    _follow(memory, "M1", niche="chess")
    memory.record_prediction("M1", "chess", {"model_prob": 0.7})
    ledger = Ledger(str(tmp_path / "led.sqlite"))
    catalog = StubCatalog({"M1": {"status": "finalized", "outcome_yes": True}})
    reporter = FakeReporter()

    def _settle():
        n = SettlementPoller().poll(
            memory, ledger, catalog, reporter, niches={"chess": object()})
        return {"settled": n}

    predicted: list[str] = []

    def _predict(row, niche):
        predicted.append(row["market_id"])
        return {"market_id": row["market_id"], "niche": "chess",
                "probability": 0.62, "confidence": 0.3}

    ritual = _build(
        memory, config,
        pool=lambda n: [ScoredMarket("M1", 0.6, MarketType.HEAD_TO_HEAD)],
        settle=_settle, predict=_predict)
    record = ritual.run()

    assert record.step_3b_settlement.get("settled") == 1
    assert predicted == []
    assert record.step_4_decisions.get("decisions_made") == []
    ledger.close()
