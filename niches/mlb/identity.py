"""MLB cross-source identity — one place that answers "who is this?".

Single responsibility: turn whatever string or external id a data source hands
us (a Kalshi short code, a full team name from The Odds API, a SportsDataIO team
Key or PlayerID, a probable-starter name) into the SAME canonical MLB identity —
``team_id`` (MLB Stats API) for teams, ``mlb_id`` for players — so no two feeds
can ever disagree about who is who or which team is which.

It is a thin coordinator over the pieces that already own the knowledge:
  - team identity: the curated 30-team crosswalk (``known_teams``) via
    ``MLBTeamResolver``, plus the SportsDataIO-key reverse lookup;
  - player identity: the persistent ``mlb_players`` store + live Stats API via
    ``MLBPlayerKnowledge``.

Holds no prediction math and no provider HTTP — sources stay dumb pipes, this
stays the single junction every provider's records pass through to be stamped
with a canonical id before a model ever sees them.
"""

from __future__ import annotations

import logging
from typing import Optional

from niches.mlb.known_teams import team_by_sportsdataio_key
from niches.mlb.player_knowledge import MLBPlayerKnowledge
from niches.mlb.player_names import normalize_player_name
from niches.mlb.team_resolver import MLBTeamResolver

log = logging.getLogger(__name__)


class MLBIdentity:
    """The single junction for canonical MLB team/player identity.

    Constructed from the memory facade and the live Stats API source; both may
    be None in light contexts (the team path is fully curated and works
    offline, the player crosswalk simply can't persist without memory)."""

    def __init__(self, memory=None, mlb_api=None,
                 team_resolver: Optional[MLBTeamResolver] = None) -> None:
        self.memory = memory
        self.mlb_api = mlb_api
        self._team_resolver = team_resolver or MLBTeamResolver(
            memory=memory, mlb_api=mlb_api)

    # ----------------------------------------------------------- teams
    def resolve_team(self, identifier: str) -> Optional[dict]:
        """A display name / abbreviation / nickname / Kalshi short / full name
        (as The Odds API gives) → ``{team_id, canonical_name, kalshi_short}`` or
        None. Never fabricates a team."""
        return self._team_resolver.resolve(identifier)

    def resolve_team_by_sportsdataio_key(self, key: str) -> Optional[dict]:
        """A SportsDataIO team Key ("NYY", "OAK") → the same canonical team
        record, or None. Curated and offline — no fuzzy matching."""
        hit = team_by_sportsdataio_key(key)
        if hit is None:
            return None
        team_id, canonical, short = hit
        return {"team_id": team_id, "canonical_name": canonical,
                "kalshi_short": short, "source": "sportsdataio_key"}

    # ---------------------------------------------------------- players
    def player_knowledge(self) -> Optional[MLBPlayerKnowledge]:
        """The read-through player id/stats cache, or None without memory."""
        repo = getattr(self.memory, "mlb_players", None) \
            if self.memory is not None else None
        if repo is None:
            return None
        return MLBPlayerKnowledge(repo, self.mlb_api)

    def resolve_player_id(self, name: str, mlb_id=None,
                          team_id=None) -> Optional[int]:
        """The player's canonical MLB id (the hub all provider keys hang off),
        resolving + remembering it. None when unresolvable and no memory."""
        know = self.player_knowledge()
        if know is None:
            return int(mlb_id) if mlb_id else None
        return know.resolve_id(name, mlb_id=mlb_id, team_id=team_id)

    def link_player_external_ids(self, name: str, mlb_id=None,
                                 sportsdataio_id=None, odds_api_name=None,
                                 fangraphs_id=None) -> None:
        """Record a player's external-provider keys against their canonical row
        so the same person is recognized across feeds. No-op without memory."""
        repo = getattr(self.memory, "mlb_players", None) \
            if self.memory is not None else None
        if repo is None:
            return
        name_key = normalize_player_name(name)
        if not name_key:
            return
        repo.link_external_ids(
            name_key, sportsdataio_id=(str(sportsdataio_id)
                                       if sportsdataio_id is not None else None),
            odds_api_name=odds_api_name,
            fangraphs_id=(str(fangraphs_id)
                          if fangraphs_id is not None else None),
            mlb_id=int(mlb_id) if mlb_id else None, display_name=name)
