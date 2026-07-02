"""The hard pre-publish gate at the niche's publication choke point: cards with
a disqualifying validation flag (or an unplaceable prop type) never reach the
cached board / feed, and every suppression is durably recorded with its reason.
"""

from niches.mlb.niche import MLBNiche
from store.market_memory import MarketMemory


def _card(player="Big Slugger", market_type="player_home_run", side="YES",
          flags=(), game_pk=777):
    return {"game_pk": game_pk, "player": player, "player_id": 42,
            "market_type": market_type, "side": side,
            "evidence": {"validation_flags": list(flags)}}


def _niche(config):
    niche = MLBNiche(config)
    niche.memory = MarketMemory(":memory:")
    return niche


def test_clean_cards_pass_the_gate(config):
    niche = _niche(config)
    try:
        cards = [_card(), _card(player="Ace Starter",
                                market_type="player_strikeouts")]
        assert niche._gate_cards(cards) == cards
        assert niche.memory.mlb_thesis.rejection_counts()["total"] == 0
    finally:
        niche.memory.close()


def test_disqualified_card_is_dropped_and_recorded(config):
    niche = _niche(config)
    try:
        good = _card()
        bad = _card(player="Ghost Runner",
                    flags=["scratched:not_in_confirmed_lineup"])
        assert niche._gate_cards([good, bad]) == [good]
        counts = niche.memory.mlb_thesis.rejection_counts()
        assert counts["total"] == 1
        assert counts["by_reason"] == {"scratched:not_in_confirmed_lineup": 1}
    finally:
        niche.memory.close()


def test_advisory_flags_pass_the_gate(config):
    niche = _niche(config)
    try:
        card = _card(flags=["thin_enrichment:statcast", "lineup_not_confirmed"])
        assert niche._gate_cards([card]) == [card]
    finally:
        niche.memory.close()


def test_unoffered_prop_type_is_dropped(config):
    # Shrink the books' vocabulary so total bases is no longer placeable.
    config.the_odds_api_player_prop_markets = ["batter_home_runs"]
    config.the_odds_api_known_offered_markets = ["batter_home_runs"]
    niche = _niche(config)
    try:
        hr = _card()
        tb = _card(player="Gap Hitter", market_type="player_total_bases")
        assert niche._gate_cards([hr, tb]) == [hr]
        counts = niche.memory.mlb_thesis.rejection_counts()
        assert counts["by_reason"] == {"prop_type_not_offered": 1}
    finally:
        niche.memory.close()


def test_rejections_are_idempotent_per_game_player_type_reason(config):
    niche = _niche(config)
    try:
        bad = _card(flags=["no_matched_game"])
        niche._gate_cards([bad])
        niche._gate_cards([dict(bad)])          # the same game re-attempted
        assert niche.memory.mlb_thesis.rejection_counts()["total"] == 1
    finally:
        niche.memory.close()


def test_gate_never_raises_without_memory(config):
    niche = MLBNiche(config)                     # memory not injected
    bad = _card(flags=["unresolved_player_id"])
    assert niche._gate_cards([bad]) == []        # still gated, just not logged
