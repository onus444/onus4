"""Normalizer for the Lichess source.

Maps ``LichessSource`` rating/game records into a canonical ``PlayerStats`` —
the same canonical shape the Chess.com normalizer produces, so the chess niche
treats both sources identically.
"""

from __future__ import annotations

from data_normalization.canonical_shapes import CanonicalMeta, PlayerStats


class LichessNormalizer:
    """Wraps ``LichessSource`` and returns canonical ``PlayerStats``."""

    source_name = "lichess"

    def __init__(self, source) -> None:
        self.source = source

    def get_player_stats(self, username: str,
                         time_control: str | None = None) -> PlayerStats:
        """Player ratings + recent games as canonical ``PlayerStats``. See
        ``ChessCOMNormalizer.get_player_stats`` — identical contract."""
        q = {"username": username, "time_control": time_control}
        if self.source is None:
            return PlayerStats.empty(self.source_name, "disabled",
                                     "lichess source not registered", q,
                                     player_name=username)
        if not username:
            return PlayerStats.empty(self.source_name, "entity_not_found",
                                     "no username given", q)
        try:
            ratings = self.source.get({"kind": "player", "username": username})
        except Exception as exc:  # noqa: BLE001
            return PlayerStats.empty(self.source_name, "source_unavailable",
                                     str(exc)[:200], q, player_name=username)
        ratings = ratings or []
        if not ratings:
            return PlayerStats.empty(self.source_name, "entity_not_found",
                                     "no rating records", q,
                                     player_name=username)

        matched = None
        if time_control:
            for r in ratings:
                if (r.get("player") == username.lower()
                        and r.get("time_control") == time_control
                        and r.get("rating") is not None):
                    matched = r
                    break
            if matched is None:
                return PlayerStats.empty(
                    self.source_name, "source_returned_empty",
                    f"no {time_control} rating for {username}", q,
                    player_name=username)

        try:
            games = self.source.get({"kind": "recent_games",
                                     "username": username}) or []
        except Exception:  # noqa: BLE001 — games are optional enrichment
            games = []

        extras = {"ratings": ratings, "recent_games": games}
        if matched is not None:
            extras.update({"time_control": matched.get("time_control"),
                           "rating": matched.get("rating"),
                           "rd": matched.get("rd"),
                           "prov": matched.get("prov")})
        return PlayerStats(
            player_name=username.lower(),
            games_played=(matched.get("games") if matched else None),
            extras=extras,
            meta=CanonicalMeta.ok(self.source_name, q),
        )
