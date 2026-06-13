"""Market prioritization — the Sprint 5 "deep, not wide" fix.

Discovery now finds the right markets, but predicting on all ~1,000+ of them
every cycle drowns Discord and starves the AI researcher of depth. The
prioritizer ranks claimed markets by edge potential so only the top-N per niche
(``max_predictions_per_cycle``) get the full prediction + AI pipeline. Everything
else is tracked in memory with its score and reason, never predicted on.

The scoring inputs are fixed by the spec; the exact math is the builder's call.
Each component is independently monotonic and combined as a weighted sum, so the
final score moves the right way with each input:

    score = 0.30·volume + 0.25·liquidity + 0.20·time_to_close + 0.25·data
            (+ a small memory calibration bonus, clamped to [0,1])

A market with a tight two-sided book, healthy volume, a close 1-7 days out, and
both participants covered by our data sources scores near 1.0; an illiquid,
far-dated market with unknown participants scores near 0.
"""

from __future__ import annotations

import datetime
import logging
import math
import time
from dataclasses import dataclass
from typing import Optional

from config import cfg_get

log = logging.getLogger(__name__)

# Volume at which the volume component saturates (≈ $100K notional).
_VOL_REF = 100_000.0
# Spread (in YES dollars) at or above which liquidity scores ~0.
_MAX_USEFUL_SPREAD = 0.20
# The ideal close window: 1-7 days out (too far = noisy, too close = no time).
_IDEAL_MAX_HOURS = 7 * 24

_WEIGHTS = {"volume": 0.30, "liquidity": 0.25, "time": 0.20, "data": 0.25}


@dataclass
class PrioritizedMarket:
    market: object          # DiscoveredMarket
    score: float
    rank: int
    reasoning: str          # one line: "high volume + closes in 2 days + ..."


class MarketPrioritizer:
    """Ranks discovered markets by edge potential. Only the top-N per niche get
    the full prediction pipeline; the rest are tracked but not predicted on."""

    def __init__(self, config=None, memory=None) -> None:
        self.config = config
        self.memory = memory

    def prioritize(self, markets: list, niche: str,
                   now: Optional[float] = None) -> list[PrioritizedMarket]:
        """Score and rank ``markets`` for ``niche``. Returns a ranked list
        (highest score first, rank 1..n). The caller takes the top-N."""
        now = now if now is not None else time.time()
        skip_hours = cfg_get(self.config, "skip_markets_closing_within_hours", 2)
        cal_bonus = self._memory_bonus(niche)

        scored: list[PrioritizedMarket] = []
        for m in markets:
            score, parts = self._score_one(m, niche, now, skip_hours)
            score = max(0.0, min(1.0, score + cal_bonus))
            scored.append(PrioritizedMarket(
                market=m, score=round(score, 4), rank=0,
                reasoning=self._reasoning(parts, now, m)))
        scored.sort(key=lambda pm: pm.score, reverse=True)
        for i, pm in enumerate(scored, 1):
            pm.rank = i
        return scored

    # ------------------------------------------------------------------
    def _score_one(self, market, niche: str, now: float,
                   skip_hours: float) -> tuple[float, dict]:
        vol = self._volume_score(getattr(market, "volume", 0) or 0)
        liq = self._liquidity_score(getattr(market, "yes_bid", None),
                                    getattr(market, "yes_ask", None))
        hours = _hours_to_close(getattr(market, "closes_at", ""), now)
        tim = self._time_score(hours, skip_hours)
        data = self._data_richness(market, niche)
        score = (_WEIGHTS["volume"] * vol + _WEIGHTS["liquidity"] * liq
                 + _WEIGHTS["time"] * tim + _WEIGHTS["data"] * data)
        return score, {"volume": vol, "liquidity": liq, "time": tim,
                       "data": data, "hours": hours}

    @staticmethod
    def _volume_score(volume: int) -> float:
        """Log-scaled volume in [0,1], monotonically increasing."""
        if volume <= 0:
            return 0.0
        return min(1.0, math.log10(volume + 1) / math.log10(_VOL_REF + 1))

    @staticmethod
    def _liquidity_score(bid: Optional[float], ask: Optional[float]) -> float:
        """Tight, two-sided book → high. One-sided / no quotes → 0."""
        if bid is None or ask is None:
            return 0.0
        spread = max(0.0, float(ask) - float(bid))
        return max(0.0, 1.0 - spread / _MAX_USEFUL_SPREAD)

    @staticmethod
    def _time_score(hours: Optional[float], skip_hours: float) -> float:
        """Peaks in the 1-7 day window; decays for far-dated markets; near-zero
        for markets closing too soon to research. Monotonically rewards markets
        closer to (but not inside) the too-soon cutoff."""
        if hours is None:
            return 0.3                      # unknown close — neutral
        if hours < skip_hours:
            return 0.05                     # too close to research
        if hours <= _IDEAL_MAX_HOURS:
            return 1.0                      # the sweet spot
        return _IDEAL_MAX_HOURS / hours     # decays toward 0 as it goes further out

    def _data_richness(self, market, niche: str) -> float:
        """Do we have data covering this market's subjects? Proxy: did metadata
        extraction resolve both participants? For chess that's player_a/player_b
        being in Lichess/Chess.com territory; for CS2 it's team_a/team_b. Both
        resolved → 1.0; one → 0.6; neither → 0.3."""
        meta = getattr(market, "metadata", {}) or {}
        if niche == "chess":
            a, b = meta.get("player_a"), meta.get("player_b")
        else:
            a, b = meta.get("team_a"), meta.get("team_b")
        if a and b:
            return 1.0
        if a or b:
            return 0.6
        return 0.3

    def _memory_bonus(self, niche: str) -> float:
        """A small bonus when recent calibration in this niche is strong — we
        have demonstrated edge here, so its markets are worth more attention.
        Bounded to [0, 0.1]. No-op without memory or samples."""
        memory = self.memory
        if memory is None:
            return 0.0
        try:
            cal = memory.get_recent_calibration(niche, n=20)
        except Exception:  # noqa: BLE001 — bonus is best-effort
            return 0.0
        hit = cal.get("hit_rate")
        if not cal.get("n") or hit is None:
            return 0.0
        # hit_rate 0.5 → 0 bonus; 1.0 → +0.1.
        return max(0.0, min(0.1, (hit - 0.5) * 0.2))

    @staticmethod
    def _reasoning(parts: dict, now: float, market) -> str:
        bits = []
        v = parts["volume"]
        bits.append("high volume" if v >= 0.66 else
                    "moderate volume" if v >= 0.33 else "thin volume")
        liq = parts["liquidity"]
        if liq <= 0.0:
            bits.append("no two-sided quotes")
        elif liq >= 0.66:
            bits.append("tight spread")
        else:
            bits.append("wide spread")
        hours = parts["hours"]
        if hours is None:
            bits.append("close time unknown")
        elif hours < 48:
            bits.append(f"closes in {hours/24:.1f}d")
        else:
            bits.append(f"closes in {hours/24:.0f}d")
        d = parts["data"]
        bits.append("both subjects covered" if d >= 1.0 else
                    "one subject covered" if d >= 0.6 else
                    "subjects not resolved")
        return " + ".join(bits)


def _hours_to_close(closes_at, now: float) -> Optional[float]:
    """Hours from ``now`` until a market's ISO/epoch close time, or None."""
    if not closes_at:
        return None
    if isinstance(closes_at, (int, float)):
        epoch = float(closes_at)
    else:
        try:
            epoch = datetime.datetime.fromisoformat(
                str(closes_at).replace("Z", "+00:00")).timestamp()
        except (ValueError, TypeError):
            return None
    return (epoch - now) / 3600.0
