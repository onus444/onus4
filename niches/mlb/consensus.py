"""MLB bookmaker-consensus lookup — the sharp external prior for a specific game.

Single responsibility: given a game's two canonical ``team_id``s, find that game
on The Odds API consensus board and return de-vigged sportsbook probabilities
oriented to the subject team. It bridges the provider's raw team NAMES to our
canonical team IDENTITY (so a consensus line is never attached to the wrong
game) and exposes exactly what the quant models need — nothing more.

Degrades to ``None`` whenever consensus is unavailable (source keyless, monthly
budget spent, game not on the board, names unresolved), so every caller treats
consensus as a strictly optional enrichment.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

log = logging.getLogger(__name__)


@dataclass
class GameConsensus:
    """De-vigged consensus for one resolved game, subject-oriented by the
    caller. ``prob_subject`` is the moneyline win probability for the team the
    caller asked about; ``prob_over`` is for the totals line ``total_point``."""
    prob_subject: Optional[float] = None
    prob_over: Optional[float] = None
    total_point: Optional[float] = None
    books: int = 0
    empty_reason: str = "ok"

    @property
    def has_match_winner(self) -> bool:
        return self.prob_subject is not None

    @property
    def has_total(self) -> bool:
        return self.prob_over is not None and self.total_point is not None


class MLBConsensus:
    """Resolves a game's consensus from The Odds API board via canonical ids."""

    def __init__(self, normalizer, resolver) -> None:
        self._normalizer = normalizer
        self._resolver = resolver
        self._board = None        # lazily fetched once per instance

    def for_game(self, subject_team_id, opponent_team_id,
                 subject_is_home: bool) -> Optional[GameConsensus]:
        """Consensus oriented to the subject team, or None when unavailable."""
        if self._normalizer is None or self._resolver is None:
            return None
        if subject_team_id is None or opponent_team_id is None:
            return None
        home_id = subject_team_id if subject_is_home else opponent_team_id
        away_id = opponent_team_id if subject_is_home else subject_team_id

        board = self._get_board()
        if board is None or board.meta.is_empty:
            return None
        game = self._match(board, home_id, away_id)
        if game is None:
            return None
        # Orient the moneyline probability to the subject team.
        prob_subject = game.prob_home if subject_is_home else game.prob_away
        return GameConsensus(
            prob_subject=prob_subject, prob_over=game.prob_over,
            total_point=game.total_point, books=game.books)

    # ----------------------------------------------------------- internals
    def _get_board(self):
        if self._board is None:
            try:
                self._board = self._normalizer.get_consensus_board()
            except Exception as exc:  # noqa: BLE001 — consensus is optional
                log.info("mlb_consensus: board fetch failed: %s", exc)
                self._board = None
        return self._board

    def _match(self, board, home_id, away_id):
        """Find the board game whose resolved home/away ids match. Orientation-
        aware: the board's home_team must resolve to ``home_id``."""
        for g in board.games:
            gh = self._resolve_id(g.home_team)
            ga = self._resolve_id(g.away_team)
            if gh == home_id and ga == away_id:
                return g
        return None

    def _resolve_id(self, name):
        rec = self._resolver.resolve(name) if name else None
        return rec.get("team_id") if rec else None
