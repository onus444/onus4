"""Soccer market vocabulary — types, odds keys, nouns, call text.

Single responsibility: the one place soccer's bet types are named, mapped to
The Odds API's market keys, and rendered as human text. League-prefixed
through ``LeagueSpec.market_type`` so EPL and a future competition can never
collide in any shared store. Mirrors ``niches/basketball/labels.py``'s role;
the generic threshold-to-words rules come from ``props_core.lines``.

The launch menu is the researched, offered set (docs/epl_plan.md): shots on
target, shots, anytime goalscorer, assists, keeper saves. The E0 probe
confirmed the Odds API market KEYS but read them preseason (all "not offered"
a month before kickoff, as expected) — ``STATS`` is therefore the modeled set,
while the offered-market check at publish time is what actually gates a
publish, exactly as in the other sports.
"""

from __future__ import annotations

from niches.soccer.league import LeagueSpec
from props_core.lines import prop_call_label, prop_line_label  # noqa: F401

# The stats this package models, in display order. 'goal' is the anytime
# goalscorer YES/NO market (an at-least-1 threshold, like MLB's home run).
STATS = ("shots_on_target", "shots", "goal", "assists", "saves")

# Stats whose prop is a YES/NO "did it happen at least once" call rather than
# an over/under line — the threshold_mode the staging + settlement read.
AT_LEAST_STATS = ("goal",)

# stat → The Odds API market key (identical for every soccer competition —
# the reason a second league is config, not code).
_ODDS_KEY = {
    "shots_on_target": "player_shots_on_target",
    "shots": "player_shots",
    "goal": "player_goal_scorer_anytime",
    "assists": "player_assists",
    "saves": "player_saves",
}

# stat → the noun receipts and calls speak in.
_STAT_NOUN = {
    "shots_on_target": "shots on target",
    "shots": "shots",
    "goal": "goals",
    "assists": "assists",
    "saves": "saves",
}

# stat → the human bet-type label (the site badge).
_TYPE_LABEL = {
    "shots_on_target": "Player Shots on Target",
    "shots": "Player Shots",
    "goal": "Anytime Goalscorer",
    "assists": "Player Assists",
    "saves": "Goalkeeper Saves",
}

# stat → the box-line key the settlement read uses (soccer_data's vocabulary).
_BOX_KEY = {"shots_on_target": "sot", "shots": "sh", "goal": "goals",
            "assists": "ast", "saves": "saves"}


class SoccerLabels:
    """One competition's resolved vocabulary — every map above, keyed by the
    namespaced market_type the engine stores."""

    def __init__(self, league: LeagueSpec) -> None:
        self.league = league
        self.market_types = tuple(league.market_type(s) for s in STATS)
        self._stat_by_type = {league.market_type(s): s for s in STATS}

    def stat_of(self, market_type) -> str | None:
        return self._stat_by_type.get(str(market_type or ""))

    def threshold_mode(self, market_type) -> str:
        """'at_least' for the yes/no goalscorer call, 'over' for every O/U
        line — the one place soccer's two prop shapes are distinguished."""
        return ("at_least" if self.stat_of(market_type) in AT_LEAST_STATS
                else "over")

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
        return base or str(market_type or "Other")

    def actual_value(self, market_type, box_line: dict | None):
        """The settled stat for one market type from a player's box line
        (soccer_data shape). None when the stat is absent — the settlement
        abstains rather than scoring a missing number as zero (a player who
        didn't appear settles on minutes, not a fabricated 0)."""
        if not isinstance(box_line, dict):
            return None
        s = self.stat_of(market_type)
        if s is None:
            return None
        v = box_line.get(_BOX_KEY[s])
        return float(v) if v is not None else None

    def angle_call_label(self, card: dict) -> str:
        """The side-aware call text for one angle card — the sport-specific
        ingredient the props_core stamp functions take ('Erling Haaland over
        1.5 shots on target')."""
        return "{} {}".format(
            card.get("player") or "",
            prop_call_label(card.get("side"), card.get("line"),
                            card.get("threshold_mode"),
                            self.stat_noun(card.get("market_type")))).strip()
