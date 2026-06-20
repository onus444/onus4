"""MLB niche coherence + standalone-eligibility hooks (player-props refactor).

Player props are independent single-player markets, so coherence-mirroring is
disabled (coherence_group always None). Standalone pricing stays gated on a
modeled player-prop market_type so the pipeline never emits an unattributable
probability on an unparsed (or legacy game) market.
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


def test_standalone_refused_for_unparsed_or_legacy_market(config):
    niche = MLBNiche(config)
    unparsed = _market("KXMLBSO-X", {"market_type": "unknown"})
    no_type = _market("KXMLBSO-X", {})
    # Legacy game markets are no longer modeled — they must not standalone-price.
    legacy = _market("KXMLBGAME-26JUN181410CLEMIL-MIL",
                     {"market_type": "match_winner"})
    assert niche.should_standalone_price(unparsed) is False
    assert niche.should_standalone_price(no_type) is False
    assert niche.should_standalone_price(legacy) is False


def test_standalone_allowed_for_modeled_player_prop(config):
    niche = MLBNiche(config)
    strikeouts = _market("KXMLBSO-26JUN20-SKENES",
                         {"market_type": "player_strikeouts",
                          "subject_player_name": "Paul Skenes", "threshold": 6.5})
    home_run = _market("KXMLBHR-26JUN20-JUDGE",
                       {"market_type": "player_home_run",
                        "subject_player_name": "Aaron Judge"})
    assert niche.should_standalone_price(strikeouts) is True
    assert niche.should_standalone_price(home_run) is True
