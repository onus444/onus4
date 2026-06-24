"""MLB player-prop bookmaker consensus — the sharp external prior for a batter.

Single responsibility: given a player and a prop type, return the de-vigged
sportsbook consensus probability (P(home run) or P(over hits)) so the prop
models can anchor against it. It resolves the day's games from the cheap
featured-odds board, then fetches event-scoped player-prop odds for at most
``max_games`` of them — a hard cap that, together with the source's monthly
credit budget, keeps the free tier alive. Builds its per-player index lazily and
once per scan; degrades to None whenever event odds are disabled, the budget is
spent, or the player isn't quoted.
"""

from __future__ import annotations

import logging
from typing import Optional

from niches.mlb.player_names import normalize_player_name

log = logging.getLogger(__name__)

# prop market_type (our vocabulary) -> The Odds API market key.
_MARKET_KEY = {
    "player_home_run": "batter_home_runs",
    "player_hits": "batter_hits",
    "player_total_bases": "batter_total_bases",
    "player_stolen_bases": "batter_stolen_bases",
    "player_strikeouts": "pitcher_strikeouts",
}


class MLBPropConsensus:
    def __init__(self, normalizer, max_games: int = 3,
                 markets: Optional[list] = None) -> None:
        self._normalizer = normalizer
        self._max_games = max(0, int(max_games))
        self._markets = markets
        self._index: Optional[dict] = None   # name_key -> {market_key: record}

    def for_player(self, player: str, market_type: str) -> Optional[dict]:
        """``{prob, point, books}`` consensus for a player's prop, or None."""
        if self._normalizer is None or self._max_games <= 0:
            return None
        market_key = _MARKET_KEY.get(market_type)
        if not market_key:
            return None
        name_key = normalize_player_name(player)
        if not name_key:
            return None
        index = self._build_index()
        rec = (index.get(name_key) or {}).get(market_key)
        if not rec or rec.get("prob") is None:
            return None
        return {"prob": rec.get("prob"), "point": rec.get("point"),
                "books": rec.get("books", 0)}

    # ----------------------------------------------------------- internals
    def _build_index(self) -> dict:
        if self._index is not None:
            return self._index
        index: dict = {}
        try:
            board = self._normalizer.get_consensus_board()
        except Exception as exc:  # noqa: BLE001 — consensus is optional
            log.info("mlb_prop_consensus: board fetch failed: %s", exc)
            self._index = index
            return index
        games = getattr(board, "games", []) or []
        # Cap the number of credit-charged event fetches; the source budget is
        # the absolute ceiling beneath this per-build cap.
        for g in games[:self._max_games]:
            event_id = getattr(g, "event_id", None) or getattr(g, "id", None)
            if not event_id:
                continue
            try:
                records = self._normalizer.get_player_props(event_id,
                                                            self._markets)
            except Exception as exc:  # noqa: BLE001
                log.info("mlb_prop_consensus: props fetch failed: %s", exc)
                records = []
            for r in records:
                nk = normalize_player_name(r.get("player"))
                if not nk:
                    continue
                index.setdefault(nk, {})[r.get("market_key")] = r
        self._index = index
        return index
