"""Market prioritization — the Sprint 6 "predict early, bet late" fix.

Discovery finds the right markets, but predicting on all ~1,000+ of them every
cycle drowns Discord and starves the AI researcher of depth. The prioritizer
ranks claimed markets so only the top-N per niche
(``max_predictions_per_cycle``) get the full prediction + AI pipeline.

Sprint 6 reweights the score around *research-ability*, not current orderbook
activity. Kalshi markets reliably show $0 volume and no quotes until close to
event time — chess Olympiad, Titled Tuesday, CS2 map markets are all open weeks
ahead with empty books. A market we know how to analyze, closing in 1-14 days,
with data covering its subjects, deserves a prediction even at $0 volume; the
edge engine downstream still won't *bet* without a book.

    score = 0.40·data + 0.25·time + 0.15·memory + 0.10·volume + 0.10·liquidity

Each component is independently monotonic and combined as a weighted sum, so the
final score moves the right way with each input. A market with full data
coverage and 5 days to close clears the 0.25 threshold easily at zero volume.

Single responsibility: this module *scores* markets and nothing else. It does
not decide what to do with the scores, post to Discord, or fetch data — it asks
the niche (``niche.data_richness_for``) whether subjects are covered, so niche
behaviour lives in the niche, never as a niche-name branch here.
"""

from __future__ import annotations

import datetime
import logging
import math
import time
from dataclasses import dataclass
from typing import Optional

from config import cfg_get
from niches.base import MARKET_TYPE_PRIORITY_MULTIPLIER, MarketType

log = logging.getLogger(__name__)

# Time-to-close bands (hours) → score. Curve peaks in the 3-14 day window:
# close enough to research, far enough for liquidity to build.
_TOO_SOON_HOURS = 2
_DAY = 24
_VOL_LOG_REF = 4.0      # log10(volume) / this saturates the volume score at ~$10K
_MAX_USEFUL_SPREAD = 0.20   # spread (YES dollars) at/above which liquidity ~0

# Subject metadata key pairs used by the generic fallback when no niche object
# is supplied (e.g. a string-niche caller in tests). The niche itself owns the
# real coverage check via ``data_richness_for``.
_SUBJECT_KEY_PAIRS = (("player_a", "player_b"),
                      ("team_a", "team_b"),
                      ("subject_a", "subject_b"))

_WEIGHTS = {"data": 0.40, "time": 0.25, "memory": 0.15,
            "volume": 0.10, "liquidity": 0.10}


@dataclass
class PrioritizedMarket:
    market: object          # DiscoveredMarket
    score: float
    rank: int
    reasoning: str          # one line: "data 1.00 · time 1.00 · vol 0.30 · ..."


@dataclass
class ScoredMarket:
    """The minimal, niche-agnostic score view the startup reassessment and the
    mid-session rotation reason over. A flat dataclass (not a full
    PrioritizedMarket) so callers — and tests — never need a DiscoveredMarket."""
    market_id: str
    score: float
    market_type: object = None   # a MarketType, or None
    closes_at: str = ""
    title: str = ""

    @classmethod
    def from_prioritized(cls, pm: "PrioritizedMarket", niche=None
                         ) -> "ScoredMarket":
        m = pm.market
        market_type = None
        fn = getattr(niche, "classify_market_type", None)
        if callable(fn):
            try:
                market_type = fn(getattr(m, "series_ticker", "") or "", m)
            except Exception:  # noqa: BLE001 — classification is best-effort
                market_type = None
        return cls(market_id=getattr(m, "market_id", ""), score=pm.score,
                   market_type=market_type,
                   closes_at=getattr(m, "closes_at", "") or "",
                   title=getattr(m, "title", "") or "")


class MarketPrioritizer:
    """Ranks discovered markets by research-ability. Only the top-N per niche
    get the full prediction pipeline; the rest are tracked but not predicted on."""

    def __init__(self, config=None, memory=None) -> None:
        self.config = config
        self.memory = memory

    def prioritize(self, markets: list, niche,
                   now: Optional[float] = None) -> list[PrioritizedMarket]:
        """Score and rank ``markets`` for ``niche`` (a Niche instance or its
        name string). Returns a ranked list (highest score first, rank 1..n);
        the caller takes the top-N."""
        now = now if now is not None else time.time()
        niche_name = niche if isinstance(niche, str) else getattr(niche, "name", "")

        scored: list[PrioritizedMarket] = []
        for m in markets:
            score, parts = self._score_one(m, niche, niche_name, now)
            # Hard filter (Sprint 10 §B): a market whose type has no model is
            # dropped before scoring matters — it never gets a priority row, never
            # gets surfaced to the AI, never enters the followed list. This is what
            # stops the CS2 niche burning every cycle on ~290 KXCS2MAP markets.
            if parts.get("market_type") == MarketType.DECLINED:
                continue
            # The type multiplier can push a head-to-head above 1.0 — that is
            # intentional (a h2h with mediocre data outranks a large-field with
            # rich data). Only the lower bound is clamped so ordering is preserved.
            scored.append(PrioritizedMarket(
                market=m, score=round(max(0.0, score), 4), rank=0,
                reasoning=self._reasoning(parts)))
        scored.sort(key=lambda pm: pm.score, reverse=True)
        for i, pm in enumerate(scored, 1):
            pm.rank = i
        return scored

    # ------------------------------------------------------------------
    def _score_one(self, market, niche, niche_name: str,
                   now: float) -> tuple[float, dict]:
        data = self._compute_data_richness(market, niche)
        tim = self._compute_time_score(market, now)
        mem = self._compute_memory_score(market, niche_name)
        vol = self._volume_score(getattr(market, "volume", 0) or 0)
        liq = self._compute_liquidity_score(market)
        base = (_WEIGHTS["data"] * data + _WEIGHTS["time"] * tim
                + _WEIGHTS["memory"] * mem + _WEIGHTS["volume"] * vol
                + _WEIGHTS["liquidity"] * liq)
        market_type, multiplier = self._type_multiplier(market, niche)
        score = base * multiplier
        return score, {"data": data, "time": tim, "memory": mem,
                       "volume": vol, "liquidity": liq,
                       "market_type": market_type, "multiplier": multiplier}

    # --- market type (Sprint 10 §B): prefer the shapes that teach the most. ---
    @staticmethod
    def _type_multiplier(market, niche) -> tuple:
        """Ask the niche to classify the market's shape and look up its priority
        multiplier. A string-niche caller (tests, legacy) or a niche without the
        classifier degrades to a neutral 1.0 with no type tag."""
        fn = getattr(niche, "classify_market_type", None)
        if not callable(fn):
            return None, 1.0
        try:
            mt = fn(getattr(market, "series_ticker", "") or "", market)
        except Exception:  # noqa: BLE001 — classification is best-effort
            log.debug("prioritize: classify_market_type failed", exc_info=True)
            return None, 1.0
        return mt, MARKET_TYPE_PRIORITY_MULTIPLIER.get(mt, 1.0)

    # --- data richness (40%): can we research the subjects? Highest weight. ---
    def _compute_data_richness(self, market, niche) -> float:
        """Delegate to the niche's own coverage check when available; otherwise
        fall back to a niche-agnostic metadata heuristic. No niche-name branches
        — niche behaviour lives in the niche (Addendum D)."""
        fn = getattr(niche, "data_richness_for", None)
        if callable(fn):
            try:
                return float(fn(market))
            except Exception:  # noqa: BLE001 — coverage check is best-effort
                log.debug("prioritize: data_richness_for failed", exc_info=True)
        a, b = self._subjects(market)
        if a and b:
            return 1.0
        if a or b:
            return 0.6
        return 0.1

    # --- time to close (25%): prefer 1-14 days out. ---
    @staticmethod
    def _compute_time_score(market, now: float) -> float:
        hours = _hours_to_close(getattr(market, "closes_at", ""), now)
        if hours is None:
            return 0.5                          # unknown close — neutral
        if hours < _TOO_SOON_HOURS:
            return 0.0                          # too late to research
        if hours < 1 * _DAY:
            return 0.4                          # 2-24h
        if hours < 3 * _DAY:
            return 0.8                          # 1-3 days
        if hours <= 14 * _DAY:
            return 1.0                          # 3-14 days — the sweet spot
        if hours <= 30 * _DAY:
            return 0.7                          # 14-30 days
        return 0.4                              # >30 days — too speculative

    # --- memory familiarity (15%): have we predicted these subjects well? ---
    def _compute_memory_score(self, market, niche_name: str) -> float:
        memory = self.memory
        if memory is None or not niche_name:
            return 0.0
        score = 0.0
        # Recent calibration quality in this niche: a strong hit rate means our
        # predictions here have been paying off, so its markets earn attention.
        try:
            cal = memory.get_recent_calibration(niche_name, n=20)
        except Exception:  # noqa: BLE001 — familiarity is best-effort
            cal = {}
        hit = cal.get("hit_rate")
        if cal.get("n") and hit is not None:
            score += max(0.0, min(0.6, (hit - 0.5) * 1.2))   # 0.5→0, 1.0→0.6
        # Subject familiarity: stored learnings or settled history on either
        # participant means we start from a better prior.
        a, b = self._subjects(market)
        for subj in (a, b):
            if not subj:
                continue
            try:
                seen = (memory.get_learnings(niche_name, subject=str(subj))
                        or memory.get_market_history_for_subject(
                            niche_name, str(subj)))
            except Exception:  # noqa: BLE001
                seen = None
            if seen:
                score += 0.2
        return max(0.0, min(1.0, score))

    # --- volume (10%): nice to have, log-scaled. Most markets are $0 — OK. ---
    @staticmethod
    def _volume_score(volume: int) -> float:
        if volume <= 0:
            return 0.0
        return min(1.0, math.log10(max(1, volume)) / _VOL_LOG_REF)

    # --- liquidity (10%): has a tight, two-sided book? ---
    @staticmethod
    def _compute_liquidity_score(market) -> float:
        bid = getattr(market, "yes_bid", None)
        ask = getattr(market, "yes_ask", None)
        if bid is None or ask is None:
            return 0.0
        spread = max(0.0, float(ask) - float(bid))
        return max(0.0, 1.0 - spread / _MAX_USEFUL_SPREAD)

    # ----------------------------------------------------------- helpers
    @staticmethod
    def _subjects(market) -> tuple[Optional[str], Optional[str]]:
        meta = getattr(market, "metadata", None)
        if not isinstance(meta, dict):
            raw = getattr(market, "raw", {}) or {}
            meta = raw.get("metadata", {}) if isinstance(raw, dict) else {}
        for a_key, b_key in _SUBJECT_KEY_PAIRS:
            a, b = meta.get(a_key), meta.get(b_key)
            if a or b:
                return a, b
        return None, None

    @staticmethod
    def _reasoning(parts: dict) -> str:
        bits = [f"data {parts['data']:.2f}", f"time {parts['time']:.2f}"]
        if parts["memory"] > 0.0:
            bits.append(f"mem {parts['memory']:.2f}")
        if parts["volume"] > 0.0:
            bits.append(f"vol {parts['volume']:.2f}")
        if parts["liquidity"] > 0.0:
            bits.append(f"liq {parts['liquidity']:.2f}")
        mt = parts.get("market_type")
        mult = parts.get("multiplier", 1.0)
        if mt is not None:
            bits.append(f"type {mt.value}×{mult:.1f}")
        return " · ".join(bits)


class PortfolioRotation:
    """Manages mid-session portfolio rotation (Sprint 11 §C).

    The followed list has a fixed max-N (enforced by the prioritizer). A new
    high-scoring market can DISPLACE an existing follow when its score exceeds
    the LOWEST displaceable follow's score by at least ``displacement_margin``.

    Purely score-based and niche-agnostic: it takes the niche NAME only to scope
    the followed list, and never branches on which niche it is. Constraints honor
    the bot's commitments — a market with a recent unresolved standing decision,
    or one closing soon, is never displaced — and at most
    ``rotation_per_cycle_max`` displacements happen per niche per scan cycle.
    """

    def __init__(self, memory, config) -> None:
        self.memory = memory
        self.displacement_margin = cfg_get(
            config, "rotation_displacement_margin", 0.10)
        self.protected_decision_hours = cfg_get(
            config, "rotation_protected_decision_hours", 24)
        self.protected_closing_hours = cfg_get(
            config, "rotation_protected_closing_hours", 24)
        self.per_cycle_max = cfg_get(config, "rotation_per_cycle_max", 2)
        # niche -> displacements already done this scan cycle.
        self._done_this_cycle: dict[str, int] = {}

    def start_cycle(self) -> None:
        """Reset the per-cycle displacement budget (called once per scan cycle)."""
        self._done_this_cycle = {}

    def consider_displacement(self, niche: str, candidate,
                              now: Optional[float] = None) -> Optional[dict]:
        """Decide whether ``candidate`` (a ScoredMarket-like object exposing
        ``market_id`` and ``score``) should displace an existing follow. On
        displacement it persists the swap (+ a rotation row) and returns a dict
        describing it; otherwise returns None."""
        now = now if now is not None else time.time()
        if self._done_this_cycle.get(niche, 0) >= self.per_cycle_max:
            return None
        try:
            followed = self.memory.get_followed_markets(niche)
        except Exception:  # noqa: BLE001
            return None
        cand_id = getattr(candidate, "market_id", None)
        if not cand_id:
            return None
        if any(r.get("market_id") == cand_id for r in followed):
            return None

        # The lowest-scoring follow we're allowed to drop.
        displaceable: list[tuple] = []
        for r in followed:
            mid = r.get("market_id")
            score = r.get("priority_score")
            if not mid or score is None:
                continue
            if self._is_protected(mid, r, now):
                continue
            displaceable.append((float(score), mid, r))
        if not displaceable:
            return None
        displaceable.sort(key=lambda t: t[0])
        low_score, low_mid, low_row = displaceable[0]
        if float(candidate.score) - low_score < self.displacement_margin:
            return None

        rationale = (f"{cand_id} (score {float(candidate.score):.2f}) displaced "
                     f"{low_mid} (score {low_score:.2f}) — margin "
                     f">= {self.displacement_margin:.2f}")
        self.memory.mark_unfollowed(low_mid, f"displaced by {cand_id} (rotation)")
        self.memory.mark_following(cand_id, niche,
                                   f"displaced {low_mid} (rotation)")
        try:
            self.memory.record_portfolio_rotation(
                niche=niche, dropped_market_id=low_mid,
                dropped_market_score=low_score, added_market_id=cand_id,
                added_market_score=float(candidate.score), rationale=rationale,
                origin="mid_session")
        except Exception:  # noqa: BLE001 — rotation logging is best-effort
            log.debug("rotation: record failed", exc_info=True)
        self._done_this_cycle[niche] = self._done_this_cycle.get(niche, 0) + 1
        return {"niche": niche, "dropped_market_id": low_mid,
                "dropped_score": low_score, "added_market_id": cand_id,
                "added_score": float(candidate.score), "rationale": rationale,
                "dropped_closes_at": low_row.get("closes_at"),
                "added_closes_at": getattr(candidate, "closes_at", "")}

    def _is_protected(self, market_id: str, row: dict, now: float) -> bool:
        """A follow is protected from displacement when it carries a recent
        unresolved standing decision (we committed to it; honor that) or closes
        within the protected window (too late to be worth dropping)."""
        try:
            decision = self.memory.get_latest_decision(market_id)
        except Exception:  # noqa: BLE001
            decision = None
        if decision and decision.get("resolved_at") is None:
            age = _decision_age_hours(decision.get("decided_at"))
            if age is not None and age < self.protected_decision_hours:
                return True
        hours = _hours_to_close(row.get("closes_at", ""), now)
        if hours is not None and hours < self.protected_closing_hours:
            return True
        return False


def _decision_age_hours(decided_at) -> Optional[float]:
    """Hours since an ISO ``%Y-%m-%dT%H:%M:%SZ`` decision timestamp, or None."""
    if not decided_at:
        return None
    try:
        epoch = time.mktime(time.strptime(str(decided_at), "%Y-%m-%dT%H:%M:%SZ"))
        epoch -= time.timezone
    except (ValueError, TypeError):
        return None
    return max(0.0, (time.time() - epoch) / 3600.0)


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
