"""LeagueSpec — the one place a soccer competition's identifiers live.

Single responsibility: name everything that differs between soccer
competitions (the Premier League today; La Liga / UCL later) so the rest of
the package is written once against the spec. Adding a competition = one more
frozen instance here + its own ledger tables — no other soccer file changes.

Verified against the live sources (E0 probe): ESPN serves this league at
``soccer/eng.1``; The Odds API serves it as ``soccer_epl`` with a THREE-WAY
h2h (win / draw / win), which is why the spec also carries the draw flag —
the game-script read must know a tie is a real outcome.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class LeagueSpec:
    key: str                 # engine-wide sport key ('epl') — feed rows, state
                             # keys ({key}_live_board), repos ({key}_thesis),
                             # config prefixes ({key}_*)
    display_name: str        # 'Premier League'
    espn_sport: str          # ESPN path segment: 'soccer'
    espn_league: str         # ESPN path segment: 'eng.1'
    odds_source: str         # registered Odds-API instance name
    odds_sport_key: str      # The Odds API sport key: 'soccer_epl'
    market_prefix: str       # market_type namespace ('epl' → epl_player_shots)
    fpl_league: bool = True  # the official FPL API covers this competition
    three_way: bool = True   # a DRAW is a real result (game-script input)

    def market_type(self, stat: str) -> str:
        """The namespaced market_type for a stat ('shots_on_target' →
        'epl_player_shots_on_target') — collision-free across sports in every
        shared store by construction."""
        return f"{self.market_prefix}_player_{stat}"


EPL = LeagueSpec(
    key="epl",
    display_name="Premier League",
    espn_sport="soccer",
    espn_league="eng.1",
    odds_source="the_odds_api_epl",
    odds_sport_key="soccer_epl",
    market_prefix="epl",
)
