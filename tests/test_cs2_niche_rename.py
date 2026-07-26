"""Sprint 6 rename esports → cs2: the niche key is 'cs2' everywhere, the prompt
ships from niches/cs2/, and no 'esports' niche key leaks into production paths.
"""

from config.global_config import GlobalConfig
from niches.cs2.discovery import Cs2Discovery
from niches.cs2.niche import Cs2Niche
from niches.registry import build_discoveries, build_niches


def test_niche_key_is_cs2(config):
    niches = build_niches(config)
    assert "cs2" in niches
    assert "esports" not in niches
    assert isinstance(niches["cs2"], Cs2Niche)
    assert niches["cs2"].name == "cs2"


def test_discovery_key_is_cs2(config):
    discs = build_discoveries(config)
    assert "cs2" in discs
    assert "esports" not in discs
    assert discs["cs2"].niche_name == "cs2"


def test_prompt_loaded_from_cs2_module(config):
    niche = Cs2Niche(config)
    assert niche.__module__ == "niches.cs2.niche"
    assert "counter-strike 2" in niche.researcher_system_prompt.lower()
    assert "cs2" in niche.scope_definition.lower() \
        or "counter-strike" in niche.scope_definition.lower()


def test_config_has_no_esports_niche_keys():
    cfg = GlobalConfig()
    # Default profile is MLB + WNBA now; the rename invariant is that no
    # 'esports' key leaks anywhere and the per-niche maps still know cs2.
    assert cfg.enabled_niches == ["mlb", "wnba", "epl"]
    assert set(cfg.max_predictions_per_cycle) == {"chess", "cs2", "mlb"}
    assert "esports" not in cfg.max_predictions_per_cycle


def test_claimed_market_niche_is_cs2():
    disc = Cs2Discovery()
    markets = [{"ticker": "KXCS2-1", "series_ticker": "KXCS2",
                "event_ticker": "E", "title": "NaVi vs G2",
                "yes_bid": 0.5, "yes_ask": 0.52, "volume": 10,
                "close_time": "2026-06-20T22:00:00Z"}]
    claimed = disc.claim_markets(markets)
    assert claimed
    assert all(m.niche == "cs2" for m in claimed)


def test_no_esports_niche_key_in_production_surfaces(config):
    # The niche identity surfaces — config, registry, niche/discovery classes,
    # and the matcher's fallback-scope map — must carry no 'esports' niche key.
    # (The bundled offline sample data source keeps its own internal name; that
    # is a data-source identifier, not a niche key.)
    from discovery import niche_market_matcher as nmm

    cfg = GlobalConfig()
    assert "esports" not in cfg.enabled_niches
    assert "esports" not in cfg.max_predictions_per_cycle
    assert "esports" not in (cfg.discord_niche_webhooks or {})
    assert "esports" not in build_niches(config)
    assert "esports" not in build_discoveries(config)
    assert "esports" not in nmm._FALLBACK_SCOPE
    assert nmm.system_prompt_for("esports") is None
