"""Authoritative MLB game resolution — run once per market, before model dispatch.

Single responsibility: take a parsed ticker's metadata (team short codes + date)
and produce ONE authoritative game record — resolved team ids, the real home/away
(from the published schedule, not the ticker's AWAY+HOME convention), gamePk,
venue, start time, and probable starters — that EVERY downstream consumer keys
off: the quant models AND the AI researcher.

Why this module exists: schedule cross-validation used to live only inside the
match_winner model, so ``total_runs`` and ``series_winner`` never validated their
matchup at all, and the resolved gamePk/venue were thrown away (pitcher/weather
lookups re-derived them from date+teams). Centralizing here means resolution
runs once, the wrong-game guard protects every model uniformly, and a single
authoritative record is reused instead of re-derived.

Never raises. It distinguishes three schedule outcomes (plus an unresolved-teams
case) so the niche can act correctly:
  * MATCHED         — the exact pairing was found; trust the API's home/away.
  * MISMATCH        — the date's slate IS published but lacks this pairing; we'd
                      be pricing the wrong game → the niche abstains.
  * NOT_PUBLISHED   — the slate isn't loaded yet (far-future); keep ticker values.
  * UNRESOLVED_TEAMS — a short code didn't resolve to a team; let the model abstain.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from niches.mlb.schedule_resolver import (
    MATCHED,
    MISMATCH,
    NOT_PUBLISHED,
    MLBScheduleResolver,
)

log = logging.getLogger(__name__)

UNRESOLVED_TEAMS = "unresolved_teams"

# The metadata key the niche stamps to signal "resolution already ran"; the model
# reads it to avoid resolving a second time.
RESOLVED_STATUS_KEY = "resolved_status"


@dataclass
class GameResolution:
    """The authoritative answer for one market's game, subject-team perspective."""

    status: str
    subject_id: int | None = None
    opponent_id: int | None = None
    home_id: int | None = None
    away_id: int | None = None
    is_home: bool | None = None          # subject perspective; None for totals
    venue: str | None = None
    game_pk: object | None = None
    game_datetime: str | None = None
    probable_pitcher_subject_id: object | None = None
    probable_pitcher_opponent_id: object | None = None
    probable_pitcher_subject: str | None = None
    probable_pitcher_opponent: str | None = None
    note: str = ""

    @property
    def is_mismatch(self) -> bool:
        return self.status == MISMATCH

    @property
    def matched(self) -> bool:
        return self.status == MATCHED

    def metadata_patch(self) -> dict:
        """The resolved fields to merge onto the market's metadata. Only includes
        keys we actually resolved (never writes None over a ticker value), and
        namespaces schedule-derived facts under ``resolved_`` while reusing the
        ``probable_pitcher_*`` keys the model already understands."""
        patch: dict = {RESOLVED_STATUS_KEY: self.status}
        if self.subject_id is not None:
            patch["subject_team_id"] = self.subject_id
        if self.opponent_id is not None:
            patch["opponent_team_id"] = self.opponent_id
        if not self.matched:
            return patch
        if self.is_home is not None:
            patch["resolved_is_home"] = self.is_home
            patch["is_home"] = self.is_home   # authoritative override of the ticker
        for key, val in (
            ("resolved_game_pk", self.game_pk),
            ("resolved_home_id", self.home_id),
            ("resolved_away_id", self.away_id),
            ("resolved_venue", self.venue),
            ("resolved_game_datetime", self.game_datetime),
            ("game_datetime", self.game_datetime),
            ("probable_pitcher_subject_id", self.probable_pitcher_subject_id),
            ("probable_pitcher_opponent_id", self.probable_pitcher_opponent_id),
            ("probable_pitcher_subject", self.probable_pitcher_subject),
            ("probable_pitcher_opponent", self.probable_pitcher_opponent),
        ):
            if val is not None:
                patch[key] = val
        return patch


def resolution_from_metadata(meta: dict) -> GameResolution | None:
    """Reconstruct the GameResolution the niche already stamped, or None when
    resolution hasn't run yet (a direct model call). Lets a model reuse the
    niche's single resolution instead of resolving a second time."""
    status = meta.get(RESOLVED_STATUS_KEY)
    if status is None:
        return None
    return GameResolution(
        status=status,
        subject_id=meta.get("subject_team_id"),
        opponent_id=meta.get("opponent_team_id"),
        home_id=meta.get("resolved_home_id"),
        away_id=meta.get("resolved_away_id"),
        is_home=meta.get("resolved_is_home"),
        venue=meta.get("resolved_venue"),
        game_pk=meta.get("resolved_game_pk"),
        game_datetime=meta.get("resolved_game_datetime"),
        probable_pitcher_subject_id=meta.get("probable_pitcher_subject_id"),
        probable_pitcher_opponent_id=meta.get("probable_pitcher_opponent_id"),
        probable_pitcher_subject=meta.get("probable_pitcher_subject"),
        probable_pitcher_opponent=meta.get("probable_pitcher_opponent"),
        note="from metadata",
    )


class MLBGameResolver:
    """Resolves a parsed-ticker metadata dict to an authoritative GameResolution.

    ``team_resolver`` maps short codes → ``{team_id, ...}``; ``mlb_api`` exposes
    ``get_schedule``. Both may be None — resolution then degrades to
    UNRESOLVED_TEAMS / NOT_PUBLISHED rather than raising, so a missing collaborator
    never breaks a scan.
    """

    def __init__(self, team_resolver=None, mlb_api=None) -> None:
        self.team_resolver = team_resolver
        self.schedule = MLBScheduleResolver(mlb_api)

    def resolve(self, meta: dict) -> GameResolution:
        # Two metadata shapes: head-to-head/series carry subject/opponent (with a
        # ticker is_home); totals carry away/home with no subject. Resolve a
        # canonical (subject, opponent) pair where "subject" is team_a.
        subj_code = meta.get("subject_team") or meta.get("team_a")
        opp_code = meta.get("opponent_team") or meta.get("team_b")
        has_subject = bool(meta.get("subject_team"))
        if not subj_code or not opp_code or self.team_resolver is None:
            return GameResolution(UNRESOLVED_TEAMS, note="missing team codes")

        subj = self.team_resolver.resolve(subj_code)
        opp = self.team_resolver.resolve(opp_code)
        if subj is None or opp is None:
            return GameResolution(
                UNRESOLVED_TEAMS,
                note=f"could not resolve {subj_code!r}/{opp_code!r}")

        subject_id = subj["team_id"]
        opponent_id = opp["team_id"]
        res = self.schedule.resolve(meta.get("game_date"), subject_id, opponent_id)

        if not res.matched:
            # NOT_PUBLISHED or MISMATCH: carry the ids forward; on a mismatch the
            # niche abstains, on not-published the ticker values stand.
            return GameResolution(
                status=res.status, subject_id=subject_id,
                opponent_id=opponent_id, note=res.note)

        is_home = (res.home_id == subject_id) if has_subject else None
        game = res.game or {}
        if is_home:
            psub_id = game.get("probable_pitcher_home_id")
            popp_id = game.get("probable_pitcher_away_id")
            psub = game.get("probable_pitcher_home")
            popp = game.get("probable_pitcher_away")
        else:
            psub_id = game.get("probable_pitcher_away_id")
            popp_id = game.get("probable_pitcher_home_id")
            psub = game.get("probable_pitcher_away")
            popp = game.get("probable_pitcher_home")

        return GameResolution(
            status=MATCHED, subject_id=subject_id, opponent_id=opponent_id,
            home_id=res.home_id, away_id=res.away_id, is_home=is_home,
            venue=res.venue, game_pk=res.game_id, game_datetime=res.game_datetime,
            probable_pitcher_subject_id=psub_id,
            probable_pitcher_opponent_id=popp_id,
            probable_pitcher_subject=psub, probable_pitcher_opponent=popp,
            note=res.note)
