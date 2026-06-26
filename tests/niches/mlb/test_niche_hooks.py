"""MLB niche coherence + standalone-eligibility hooks (player-props refactor).

Player props are independent single-player markets, so coherence-mirroring is
disabled (coherence_group always None). MLB never prices a market from scratch
with the AI — every price must be a data-backed quant baseline — so standalone
pricing is always refused; a quant abstention means 'skip', not 'ask the AI'.
"""

import types

from niches.mlb.niche import MLBNiche


def _market(market_id, metadata=None):
    return types.SimpleNamespace(market_id=market_id,
                                 metadata=metadata or {})


def test_coherence_group_always_none_for_player_props(config):
    niche = MLBNiche(config)
    # Props don't pair into complementary two-sided games — nothing to mirror.
    assert niche.coherence_group(_market("KXMLBSO-26JUN20-SKENES")) is None
    assert niche.coherence_group(_market("KXSOMETHINGELSE")) is None
    assert niche.coherence_group(_market("")) is None


def test_standalone_always_refused_mlb_never_prices_from_scratch(config):
    niche = MLBNiche(config)
    unparsed = _market("KXMLBSO-X", {"market_type": "unknown"})
    no_type = _market("KXMLBSO-X", {})
    legacy = _market("KXMLBGAME-26JUN181410CLEMIL-MIL",
                     {"market_type": "match_winner"})
    # Even a fully-modeled player prop is never standalone-priced: the AI must
    # not invent a baseline. A quant abstention means skip, not from-scratch AI.
    strikeouts = _market("KXMLBSO-26JUN20-SKENES",
                         {"market_type": "player_strikeouts",
                          "subject_player_name": "Paul Skenes", "threshold": 6.5})
    home_run = _market("KXMLBHR-26JUN20-JUDGE",
                       {"market_type": "player_home_run",
                        "subject_player_name": "Aaron Judge"})
    for m in (unparsed, no_type, legacy, strikeouts, home_run):
        assert niche.should_standalone_price(m) is False


def test_predictions_live_false_in_thesis_only_mode(config):
    # Thesis-only is the default (Kalshi pipeline off): the prediction ledger is
    # frozen, so MLB reports its predictions as NOT live — the auditor will judge
    # it by angles, not stale predictions.
    config.kalshi_pipeline_enabled = False
    assert MLBNiche(config).predictions_live is False


def test_predictions_live_true_when_kalshi_pipeline_on(config):
    # Flip the trading pipeline on and the ledger fills again — predictions are
    # live and the auditor should sample them as usual.
    config.kalshi_pipeline_enabled = True
    assert MLBNiche(config).predictions_live is True
