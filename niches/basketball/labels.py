"""Basketball market vocabulary — types, odds keys, nouns, call text.

Single responsibility: the one place basketball's bet types are named, mapped
to The Odds API's market keys, and rendered as human text. League-prefixed
through ``LeagueSpec.market_type`` so WNBA and NBA rows can never collide in
any shared store. Mirrors ``niches/mlb/labels.py``'s role; the generic
threshold-to-words rules come from ``props_core.lines``.
"""

from __future__ import annotations

from niches.basketball.league import LeagueSpec
from props_core.lines import prop_call_label, prop_line_label  # noqa: F401

# The five Chalkboard-style stats this package models, in display order.
STATS = ("points", "rebounds", "assists", "threes", "pra")

# stat → The Odds API market key (identical for WNBA and NBA — the reason the
# NBA copy is config, not code).
_ODDS_KEY = {
    "points": "player_points",
    "rebounds": "player_rebounds",
    "assists": "player_assists",
    "threes": "player_threes",
    "pra": "player_points_rebounds_assists",
}

# stat → the noun receipts and calls speak in.
_STAT_NOUN = {
    "points": "points",
    "rebounds": "rebounds",
    "assists": "assists",
    "threes": "threes",
    "pra": "pts+reb+ast",
}

# stat → the human bet-type label (the site badge).
_TYPE_LABEL = {
    "points": "Player Points",
    "rebounds": "Player Rebounds",
    "assists": "Player Assists",
    "threes": "Player Threes",
    "pra": "Player Pts+Reb+Ast",
}

# stat → the box-line key the settlement read uses (espn_data's vocabulary).
_BOX_KEY = {"points": "pts", "rebounds": "reb", "assists": "ast",
            "threes": "tpm"}


class BasketballLabels:
    """One league's resolved vocabulary — every map above, keyed by the
    namespaced market_type the engine stores."""

    def __init__(self, league: LeagueSpec) -> None:
        self.league = league
        self.market_types = tuple(league.market_type(s) for s in STATS)
        self._stat_by_type = {league.market_type(s): s for s in STATS}

    def stat_of(self, market_type) -> str | None:
        return self._stat_by_type.get(str(market_type or ""))

    def odds_api_key(self, market_type) -> str | None:
        s = self.stat_of(market_type)
        return _ODDS_KEY.get(s) if s else None

    def odds_api_keys(self) -> dict:
        """market_type → Odds API key for every modeled type (the request set
        and the offered-market check read this)."""
        return {mt: _ODDS_KEY[self._stat_by_type[mt]]
                for mt in self.market_types}

    def stat_noun(self, market_type) -> str:
        s = self.stat_of(market_type)
        return _STAT_NOUN.get(s, "") if s else ""

    def bet_type_label(self, market_type) -> str:
        s = self.stat_of(market_type)
        base = _TYPE_LABEL.get(s) if s else None
        return (f"{self.league.display_name} {base}" if base
                else str(market_type or "Other"))

    def actual_value(self, market_type, box_line: dict | None):
        """The settled stat for one market type from a player's box line
        (espn_data shape). PRA sums its three components — absent any component
        the read abstains (None) rather than under-counting a settled stat."""
        if not isinstance(box_line, dict):
            return None
        s = self.stat_of(market_type)
        if s is None:
            return None
        if s == "pra":
            parts = [box_line.get(k) for k in ("pts", "reb", "ast")]
            if any(p is None for p in parts):
                return None
            return float(sum(float(p) for p in parts))
        v = box_line.get(_BOX_KEY[s])
        return float(v) if v is not None else None

    def angle_call_label(self, card: dict) -> str:
        """The side-aware call text for one angle card — the sport-specific
        ingredient the props_core stamp functions take ('Nneka Ogwumike over
        11.5 points')."""
        return "{} {}".format(
            card.get("player") or "",
            prop_call_label(card.get("side"), card.get("line"),
                            card.get("threshold_mode"),
                            self.stat_noun(card.get("market_type")))).strip()
