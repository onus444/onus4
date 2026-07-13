"""Normalizer for The Odds API consensus source.

Turns the source's median bookmaker odds into a canonical consensus board:
de-vigged win probabilities (moneyline) and over probability (totals) per game,
with provenance meta. De-vigging is generic odds math and lives here (raw odds →
clean probabilities); matching a game's raw team names to canonical MLB ids is a
niche concern and stays in ``niches/mlb/consensus.py``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from data_normalization.canonical_shapes import CanonicalMeta


@dataclass
class ConsensusGame:
    """One game's de-vigged sportsbook consensus. Probabilities are None when a
    market wasn't offered. Team names are the provider's raw display names.
    ``event_id`` is the provider's game id, used to fetch player-prop odds."""
    home_team: str
    away_team: str
    commence_time: Optional[str] = None
    prob_home: Optional[float] = None
    prob_away: Optional[float] = None
    total_point: Optional[float] = None
    prob_over: Optional[float] = None
    books: int = 0
    event_id: Optional[str] = None


@dataclass
class ConsensusBoard:
    games: list = field(default_factory=list)
    meta: CanonicalMeta = field(
        default_factory=lambda: CanonicalMeta.empty("the_odds_api",
                                                    "source_returned_empty"))


class TheOddsAPINormalizer:
    source_name = "the_odds_api"

    def __init__(self, source) -> None:
        self.source = source
        # Label meta with the actual instance's name (the WNBA instance
        # registers as 'the_odds_api_wnba'), so provenance stays truthful.
        instance_name = getattr(source, "name", None)
        if instance_name:
            self.source_name = str(instance_name)

    def get_consensus_board(self) -> ConsensusBoard:
        """Every upcoming MLB game's de-vigged consensus, or an empty board with
        the structured reason (disabled / rate_limited / source_unavailable)."""
        q = {"kind": "odds"}
        if self.source is None:
            return ConsensusBoard(meta=CanonicalMeta.empty(
                self.source_name, "disabled", "source not registered", q))
        try:
            records = self.source.get(q)
        except Exception as exc:  # noqa: BLE001
            return ConsensusBoard(meta=CanonicalMeta.empty(
                self.source_name, "source_unavailable", str(exc)[:200], q))
        if not records:
            # Distinguish "budget spent" from "no games" via the source's budget.
            reason = "rate_limited" if _budget_spent(self.source) \
                else "source_returned_empty"
            return ConsensusBoard(meta=CanonicalMeta.empty(
                self.source_name, reason, raw_query=q))
        games = [self._game(r) for r in records if r.get("home_team")]
        return ConsensusBoard(games=games,
                              meta=CanonicalMeta.ok(self.source_name, q))

    def get_player_props(self, event_id, markets=None) -> list[dict]:
        """De-vigged player-prop consensus records for ONE game's event id:
        ``[{market_key, player, prob, point, books}]``. Empty list when event
        odds are disabled, the budget is spent, or the game has no props — the
        prop models then stand on their own. One credit-charged call per event,
        cached and budget-gated by the source."""
        if self.source is None or not event_id:
            return []
        q = {"kind": "event_odds", "event_id": event_id}
        if markets:
            q["markets"] = markets
        try:
            return self.source.get(q) or []
        except Exception:  # noqa: BLE001 — consensus is optional
            return []

    def get_historical_events(self, date_iso: str) -> list[dict]:
        """Event identities (id + teams + first pitch) as of a past instant —
        how the CLV grader maps yesterday's games to Odds-API event ids. Empty
        on any failure (grading simply skips). Costs ~1 credit per snapshot."""
        if self.source is None or not date_iso:
            return []
        try:
            return self.source.get({"kind": "historical_events",
                                    "date": str(date_iso)}) or []
        except Exception:  # noqa: BLE001 — historical reads are optional
            return []

    def get_player_props_at(self, event_id, date_iso: str,
                            markets=None) -> list[dict]:
        """De-vigged player-prop consensus for ONE game AS OF ``date_iso`` —
        the closing line when the instant is first pitch. Same record shape as
        ``get_player_props``. Costs 10 per market per region; callers scope
        ``markets`` to what they actually need and cap their own daily spend."""
        if self.source is None or not event_id or not date_iso:
            return []
        q = {"kind": "historical_event_odds", "event_id": event_id,
             "date": str(date_iso)}
        if markets:
            q["markets"] = markets
        try:
            return self.source.get(q) or []
        except Exception:  # noqa: BLE001 — historical reads are optional
            return []

    # ----------------------------------------------------------- internals
    def _game(self, r: dict) -> ConsensusGame:
        h2h = r.get("h2h") or {}
        totals = r.get("totals") or {}
        prob_home, prob_away = _devig_two_way(h2h.get("home_dec"),
                                              h2h.get("away_dec"))
        prob_over, _ = _devig_two_way(totals.get("over_dec"),
                                      totals.get("under_dec"))
        books = max(int(h2h.get("books") or 0), int(totals.get("books") or 0))
        return ConsensusGame(
            home_team=r.get("home_team"), away_team=r.get("away_team"),
            commence_time=r.get("commence_time"),
            prob_home=prob_home, prob_away=prob_away,
            total_point=totals.get("point"), prob_over=prob_over, books=books,
            event_id=r.get("event_id"))


def _devig_two_way(dec_a, dec_b):
    """De-vig two complementary decimal-odds outcomes into probabilities that
    sum to 1. (None, None) when either side is missing or non-positive."""
    try:
        da, db = float(dec_a), float(dec_b)
    except (TypeError, ValueError):
        return None, None
    if da <= 0 or db <= 0:
        return None, None
    ia, ib = 1.0 / da, 1.0 / db
    overround = ia + ib
    if overround <= 0:
        return None, None
    return ia / overround, ib / overround


def _budget_spent(source) -> bool:
    budget = getattr(source, "budget", None)
    if budget is None:
        return False
    try:
        return not budget.can_spend(1)
    except Exception:  # noqa: BLE001
        return False
