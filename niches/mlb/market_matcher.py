"""Attach a betting venue to a thesis — the bonus layer.

Single responsibility: given the venue-agnostic theses for a game and the prop
markets a venue (Kalshi) actually lists for that game, pair each thesis with the
listed market for the same player + prop type, if one exists. The thesis is
useful on any book regardless; this just adds "…and here's where to bet it" when
the venue happens to list it.

Pure and decoupled: it takes already-prepared market refs (the niche assembles
them from its followed markets) and holds no Kalshi/memory/ticker concepts. A
thesis with no listed market simply carries ``market=None`` — the product never
depends on the venue.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from niches.mlb.player_names import normalize_player_name
from niches.mlb.thesis import Thesis

# Lines within this distance count as "the same line" (a thesis framed at 5.5
# strikeouts and a market listed at 5.5 are the same bet; 6.5 is a near-match).
_LINE_TOLERANCE = 0.01


@dataclass(frozen=True)
class MarketMatch:
    """The venue listing that expresses a thesis."""
    market_id: str
    kalshi_url: str | None
    line: float | None
    same_line: bool            # the venue's line equals the thesis's standard line


@dataclass
class MatchedThesis:
    """A thesis with its optional venue match (the deliverable unit)."""
    thesis: Thesis
    market: MarketMatch | None

    @property
    def has_market(self) -> bool:
        return self.market is not None

    def to_dict(self) -> dict:
        """A flat, JSON-able card for the board + Discord embed (the thesis with
        its venue bonus folded in)."""
        d = self.thesis.to_dict()
        d["summary_line"] = self.thesis.summary_line()
        if self.market is not None:
            d["kalshi_url"] = self.market.kalshi_url
            d["kalshi_market_id"] = self.market.market_id
            d["kalshi_line"] = self.market.line
            d["kalshi_same_line"] = self.market.same_line
        return d


def match_markets(theses: list[Thesis],
                  market_refs: list[dict]) -> list[MatchedThesis]:
    """Pair each thesis with the best listed market for the same player + prop
    type. ``market_refs`` are dicts: ``{market_id, player, market_type, line,
    kalshi_url}``. Order of ``theses`` (already conviction-ranked) is preserved."""
    by_key: dict[tuple, list[dict]] = defaultdict(list)
    for r in market_refs or []:
        key = (r.get("market_type"), normalize_player_name(r.get("player") or ""))
        by_key[key].append(r)

    out: list[MatchedThesis] = []
    for t in theses:
        cands = by_key.get(
            (t.market_type, normalize_player_name(t.player)), [])
        out.append(MatchedThesis(t, _best_match(cands, t.line)))
    return out


def _best_match(cands: list[dict], thesis_line) -> MarketMatch | None:
    """The candidate market whose line is closest to the thesis's standard line.
    A candidate with no line still matches (the type+player pairing is enough)."""
    if not cands:
        return None

    def distance(ref: dict) -> float:
        line = ref.get("line")
        if line is None or thesis_line is None:
            return 0.5          # unknown line: a weak but valid match
        try:
            return abs(float(line) - float(thesis_line))
        except (TypeError, ValueError):
            return 1e9

    best = min(cands, key=distance)
    line = best.get("line")
    same = False
    if line is not None and thesis_line is not None:
        try:
            same = abs(float(line) - float(thesis_line)) <= _LINE_TOLERANCE
        except (TypeError, ValueError):
            same = False
    return MarketMatch(market_id=best.get("market_id"),
                       kalshi_url=best.get("kalshi_url"),
                       line=line, same_line=same)
