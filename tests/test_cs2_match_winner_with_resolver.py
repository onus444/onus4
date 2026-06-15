"""S4: the CS2 match-winner model consults the team resolver — it canonicalizes
aliases before pricing, and abstains (returns None) when teams can't be
resolved confidently rather than pricing off wrong/no data."""

import time

from config.global_config import GlobalConfig
from niches.cs2.models.match_winner import Cs2MatchWinnerModel
from niches.cs2.team_resolver import CS2TeamResolver
from venues.base import Market


def _market():
    return Market(market_id="KXCS2GAME-x", venue="paper",
                  title="alpha vs gamma", yes_bid=0.45, yes_ask=0.55,
                  raw={})


def _matches():
    now = time.time()
    out = []
    script = [("alpha", "beta", "alpha"), ("alpha", "gamma", "alpha"),
              ("beta", "gamma", "beta")] * 4
    for i, (a, b, w) in enumerate(script):
        out.append({"team_a": a, "team_b": b, "winner": w,
                    "played_at": now - i * 86400, "event_tier": 2,
                    "fetched_at": now})
    return out


def test_abstains_when_neither_team_resolves():
    model = Cs2MatchWinnerModel(GlobalConfig())
    resolver = CS2TeamResolver(known_teams=set())  # nothing resolvable
    meta = {"match_type": "match_winner", "team_a": "Unknown A",
            "team_b": "Unknown B"}
    out = model.predict(_market(), meta,
                        {"matches": _matches(), "memory": None,
                         "team_resolver": resolver})
    assert out is None


def test_abstains_when_one_team_unresolved():
    model = Cs2MatchWinnerModel(GlobalConfig())
    resolver = CS2TeamResolver(known_teams={"alpha"})  # only one resolves
    meta = {"match_type": "match_winner", "team_a": "alpha",
            "team_b": "Unknown B"}
    out = model.predict(_market(), meta,
                        {"matches": _matches(), "memory": None,
                         "team_resolver": resolver})
    assert out is None


def test_prices_when_both_resolve_via_feed():
    model = Cs2MatchWinnerModel(GlobalConfig())
    resolver = CS2TeamResolver(known_teams={"alpha", "gamma"})
    meta = {"match_type": "match_winner", "team_a": "alpha",
            "team_b": "gamma"}
    out = model.predict(_market(), meta,
                        {"matches": _matches(), "memory": None,
                         "team_resolver": resolver})
    assert out is not None
    assert out.model_name == "cs2_elo_form_v1"
    assert out.quant_prob > 0.5      # alpha is the stronger side


def test_no_resolver_in_context_keeps_legacy_path():
    # Backward compatibility: without a resolver, the model prices as before.
    model = Cs2MatchWinnerModel(GlobalConfig())
    meta = {"match_type": "match_winner", "team_a": "alpha",
            "team_b": "gamma"}
    out = model.predict(_market(), meta,
                        {"matches": _matches(), "memory": None})
    assert out is not None
