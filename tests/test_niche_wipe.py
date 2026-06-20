"""Full niche wipe: the cross-store 'start completely fresh' operation clears
every niche-scoped row in memory + ledger and the MLB-only player/ticker tables,
while leaving OTHER niches untouched.
"""

import time

from core.niche_wipe import wipe_niche
from discovery.market_discovery import DiscoveredMarket
from engine.prediction import Prediction
from store.ledger import Ledger
from store.market_memory import MarketMemory


def _mem():
    return MarketMemory(":memory:")


def _seed_market(mem, niche, market_id):
    mem.upsert_market(DiscoveredMarket(
        market_id=market_id, event_ticker="E", series_ticker="KX",
        title="t", niche=niche, closes_at="2026-06-20T22:00:00Z",
        metadata={"market_type": "player_strikeouts"}))
    mem.mark_following(market_id, niche, "predicted this cycle")


def test_purge_niche_memory_clears_all_niche_rows_and_spares_others():
    mem = _mem()
    try:
        _seed_market(mem, "mlb", "KXMLBSO-1")
        _seed_market(mem, "cs2", "KXCS2-1")
        mem.mlb_players.upsert_identity("paul skenes", display_name="Paul Skenes",
                                        mlb_id=694973, team_id=10)
        mem.mlb_ticker_patterns.upsert("KXMLBSO", "player_strikeouts",
                                       {"player_field": "subtitle"}, method="llm")

        report = mem.maintenance.purge_niche("mlb")

        assert mem.markets.get_market("KXMLBSO-1") is None
        # Other niche untouched.
        assert mem.markets.get_market("KXCS2-1") is not None
        # purge_niche is memory-only — MLB tables are cleared by their owners.
        assert "discovered_markets" in report
    finally:
        mem.close()


def test_full_wipe_clears_memory_ledger_and_mlb_tables(tmp_path):
    mem = _mem()
    ledger = Ledger(":memory:")
    try:
        _seed_market(mem, "mlb", "KXMLBSO-1")
        mem.mlb_players.upsert_identity("paul skenes", mlb_id=694973)
        mem.mlb_ticker_patterns.upsert("KXMLBSO", "player_strikeouts", {},
                                       method="llm")
        ledger.record_prediction(Prediction(
            niche="mlb", market_id="KXMLBSO-1", venue="paper", quant_prob=0.6,
            final_prob=0.6, confidence=0.5, model_name="mlb_pitcher_strikeouts_v1",
            data_as_of=time.time()))

        report = wipe_niche(mem, ledger, "mlb")

        assert mem.markets.get_market("KXMLBSO-1") is None
        assert mem.mlb_players.get_by_name("paul skenes") is None
        assert mem.mlb_ticker_patterns.get("KXMLBSO") is None
        assert ledger.latest_prediction("KXMLBSO-1") is None
        assert report["mlb"]["mlb_players"] == 1
        assert report["ledger"]["predictions"] == 1
    finally:
        mem.close()
        ledger.close()


def test_wipe_requires_niche():
    mem = _mem()
    ledger = Ledger(":memory:")
    try:
        for bad in ("", None):
            try:
                wipe_niche(mem, ledger, bad)
                assert False, "expected ValueError"
            except ValueError:
                pass
    finally:
        mem.close()
        ledger.close()
