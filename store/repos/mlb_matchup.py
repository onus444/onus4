"""Per-pair MLB player-prop matchup history — the durable 'gets sharper the more
it scans' store.

One bounded context: how a (subject, opponent, market_type) prop pair has settled
over time. A subject is a player (the batter for a hits/HR prop, the pitcher for a
strikeout prop); an opponent is the specific opposing starter the batter faced
(``opponent_kind='pitcher'``) or the opposing lineup a pitcher faced
(``opponent_kind='team'``, keyed ``team:<id>``). Each settled prop appends one
game via ``record_result``; the matchup layer reads the accumulated record with
``get_pair`` at the next prediction so the model can shrink its season-rate
baseline toward the empirical pair hit-rate.

The repo holds NO baseball or shrinkage logic — just SQL. Callers pass already-
normalized keys (see ``niches/mlb/matchup_history.py``) so the store stays
niche-agnostic.
"""

from __future__ import annotations

from typing import Optional

from store.db import now_iso


class MLBMatchupRepo:
    def __init__(self, db) -> None:
        self._db = db

    def get_pair(self, subject_key: str, opponent_key: str,
                 opponent_kind: str, market_type: str) -> Optional[dict]:
        """The accumulated record for one prop pair, or None if never seen."""
        if not (subject_key and opponent_key and opponent_kind and market_type):
            return None
        rows = self._db.query(
            "SELECT * FROM mlb_matchup_history WHERE subject_key=? AND "
            "opponent_key=? AND opponent_kind=? AND market_type=? LIMIT 1",
            (subject_key, opponent_key, opponent_kind, market_type))
        return dict(rows[0]) if rows else None

    def subject_history(self, subject_key: str, market_type: str,
                        limit: int = 20) -> list[dict]:
        """Every opponent a subject has a prop record against, most-played first
        — for diagnostics / the AI prompt's 'history vs the field' context."""
        if not (subject_key and market_type):
            return []
        rows = self._db.query(
            "SELECT * FROM mlb_matchup_history WHERE subject_key=? AND "
            "market_type=? ORDER BY games DESC, updated_at DESC LIMIT ?",
            (subject_key, market_type, int(max(1, limit))))
        return [dict(r) for r in rows]

    def record_result(self, subject_key: str, opponent_key: str,
                      opponent_kind: str, market_type: str, outcome_yes: bool,
                      line: Optional[float] = None,
                      game_pk: Optional[int] = None) -> None:
        """Append one settled game to a pair's record: ``games`` += 1 and
        ``yes_count`` += 1 when the prop hit (the over / the home run). Creates
        the row on first sighting and stamps recency context. Idempotent only at
        the row level — each call is one more game, so callers must invoke it once
        per settled prop (the settlement hook does exactly that)."""
        if not (subject_key and opponent_key and opponent_kind and market_type):
            return
        yes = 1 if outcome_yes else 0
        ts = now_iso()
        self._db.execute(
            "INSERT INTO mlb_matchup_history "
            "(subject_key, opponent_key, opponent_kind, market_type, games, "
            "yes_count, last_line, last_outcome_yes, last_game_pk, "
            "first_seen_at, updated_at) VALUES (?,?,?,?,1,?,?,?,?,?,?) "
            "ON CONFLICT(subject_key, opponent_key, opponent_kind, market_type) "
            "DO UPDATE SET games=mlb_matchup_history.games+1, "
            "yes_count=mlb_matchup_history.yes_count+excluded.yes_count, "
            "last_line=excluded.last_line, "
            "last_outcome_yes=excluded.last_outcome_yes, "
            "last_game_pk=COALESCE(excluded.last_game_pk, "
            "mlb_matchup_history.last_game_pk), "
            "updated_at=excluded.updated_at",
            (subject_key, opponent_key, opponent_kind, market_type, yes,
             line, yes, game_pk, ts, ts))

    def purge_all(self) -> int:
        """Delete every pair record — the matchup-history half of a full MLB wipe
        (the table is MLB-only, no niche column). Returns rows removed."""
        n = self._db.query(
            "SELECT COUNT(*) AS c FROM mlb_matchup_history")[0]["c"]
        self._db.execute("DELETE FROM mlb_matchup_history")
        return int(n)
