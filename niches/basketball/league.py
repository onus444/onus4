"""LeagueSpec — the one place a basketball league's identifiers live.

Single responsibility: name everything that differs between basketball leagues
(WNBA today, NBA later) so the rest of the package is written once against the
spec. Adding the NBA = one more frozen instance here + its own ledger tables —
no other basketball file changes.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class LeagueSpec:
    key: str                 # the engine-wide sport key ('wnba') — feed rows,
                             # state keys ({key}_live_board), memory repos
                             # ({key}_thesis), config prefixes ({key}_*)
    display_name: str        # 'WNBA'
    espn_sport: str          # ESPN path segment: 'basketball'
    espn_league: str         # ESPN path segment: 'wnba'
    odds_source: str         # registered Odds-API instance name
    market_prefix: str       # market_type namespace ('wnba' → wnba_player_points)

    def market_type(self, stat: str) -> str:
        """The namespaced market_type for a stat ('points' →
        'wnba_player_points') — collision-free across sports in every shared
        store by construction."""
        return f"{self.market_prefix}_player_{stat}"


WNBA = LeagueSpec(
    key="wnba",
    display_name="WNBA",
    espn_sport="basketball",
    espn_league="wnba",
    odds_source="the_odds_api_wnba",
    market_prefix="wnba",
)
