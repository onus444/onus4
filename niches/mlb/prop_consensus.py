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
import time
from typing import Optional

from niches.mlb.labels import ODDS_API_MARKET_KEYS as _MARKET_KEY
from niches.mlb.player_names import normalize_player_name

log = logging.getLogger(__name__)


class MLBPropConsensus:
    def __init__(self, normalizer, max_games: int = 3,
                 markets: Optional[list] = None,
                 window_hours: Optional[float] = None,
                 market_keys: Optional[dict] = None) -> None:
        self._normalizer = normalizer
        # market_type → odds-api key: MLB's crosswalk by default; another sport
        # (basketball) injects its own so this lookup stays sport-agnostic.
        self._market_keys = market_keys if market_keys is not None \
            else _MARKET_KEY
        self._max_games = max(0, int(max_games))
        self._markets = markets
        # Only spend credits on games within this many hours of first pitch (or
        # already live) — the delivery window. None disables the filter (fetch
        # the first ``max_games`` upcoming games regardless).
        self._window_hours = (float(window_hours)
                              if window_hours is not None else None)
        self._index: Optional[dict] = None   # name_key -> {market_key: record}

    # ------------------------------------------------------------- module
    def for_player(self, player: str, market_type: str) -> Optional[dict]:
        """``{prob, point, books, pos_dec, neg_dec}`` consensus for a player's
        prop, or None. ``prob`` is the de-vigged event probability; ``pos_dec``
        / ``neg_dec`` are the median OFFERED decimal prices for the Yes/Over and
        No/Under sides (vig included; None when a side wasn't quoted) — what a
        bettor actually gets, for honest EV and the displayed book line."""
        if self._normalizer is None or self._max_games <= 0:
            return None
        market_key = self._market_keys.get(market_type)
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
                "books": rec.get("books", 0),
                "pos_dec": rec.get("pos_dec"), "neg_dec": rec.get("neg_dec")}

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
        # Concentrate spend on games in the delivery window (about to start /
        # live), then cap the number of credit-charged event fetches; the source
        # budget is the absolute ceiling beneath this per-build cap.
        games = self._in_window(games)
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

    def _in_window(self, games: list) -> list:
        """Games within the delivery window (first pitch <= window_hours away, or
        already started), soonest first, so credits go to games about to start —
        not the whole day's board at once. Games with an unparseable start time
        are kept (fail open). Returns all games unchanged when no window is set."""
        if self._window_hours is None:
            return games
        now = time.time()
        horizon = now + self._window_hours * 3600.0
        keep: list = []
        for g in games:
            start = _commence_epoch(getattr(g, "commence_time", None))
            # No parseable start → keep (don't silently drop a game we can't time).
            if start is None or start <= horizon:
                keep.append((start if start is not None else now, g))
        keep.sort(key=lambda pair: pair[0])
        return [g for _, g in keep]


def _commence_epoch(commence_time) -> Optional[float]:
    """Epoch seconds for an ISO-8601 commence time (``2026-07-02T23:07:00Z`` or
    with an offset), or None when absent/unparseable. Tolerates the trailing
    ``Z`` that ``datetime.fromisoformat`` rejects on older Pythons."""
    if not commence_time:
        return None
    from datetime import datetime
    s = str(commence_time).strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(s).timestamp()
    except (ValueError, TypeError):
        return None
