"""Niche ABC — the primary plugin boundary of onus4.

A niche owns everything domain-specific: which markets it cares about, which
data sources it subscribes to, its feature engineering, and its quant model.
Adding a new niche = new folder implementing this ABC + registry entry.
No core edits, ever.
"""

from __future__ import annotations

import abc
from typing import Optional

from engine.prediction import Prediction
from venues.base import Market


class Niche(abc.ABC):
    """One prediction-market domain (chess, cs2, ...)."""

    # Metadata key pairs that name the two participants a market is about. The
    # default ``subjects_of`` tries these in order, so a niche whose discovery
    # writes any of them needs no override.
    _SUBJECT_KEY_PAIRS = (("player_a", "player_b"),
                          ("team_a", "team_b"),
                          ("subject_a", "subject_b"))

    name: str = "abstract"
    # Data source names (see data_sources registry) this niche subscribes to.
    data_source_names: list[str] = []

    def __init__(self, config) -> None:
        self.config = config
        # Optional MarketMemory, injected by the orchestrator after build so
        # niches can read learnings/history at prediction time. None in
        # contexts without memory (backtests, unit tests) — always guard with
        # ``getattr(self, "memory", None)``.
        self.memory = None

    @abc.abstractmethod
    def match_market(self, market: Market) -> bool:
        """True if this market belongs to this niche. Called on every market
        the venue lists; keep it cheap (string checks, no network)."""

    @abc.abstractmethod
    def predict(self, market: Market) -> Optional[Prediction]:
        """Produce a calibrated probability for the market's YES outcome,
        or None if the niche can't price this market (missing data, can't
        parse participants, etc.). Returning None is always safe — the
        orchestrator just skips the market."""

    @abc.abstractmethod
    def backtest(self, limit: int = 200) -> dict:
        """Run the quant model over historical data and return calibration
        metrics (brier, log_loss, n). Must be runnable offline; it's the
        honesty check on the model before any money — paper or real — is
        routed through it."""

    # ------------------------------------------------------------- prompts
    # Sprint 5 (Addendum A): each niche is its own analytical discipline. The
    # AI researcher is addressed as a DOMAIN EXPERT for the niche, not a generic
    # prediction-market analyst — CS2 analysis (map veto, HLTV ratings, LAN vs
    # online) and chess analysis (time control, RD, opening prep) are not
    # interchangeable. There is no central prompt registry: a new niche ships
    # its own prompt as part of its module.
    @property
    @abc.abstractmethod
    def researcher_system_prompt(self) -> str:
        """Niche-specific system prompt for the AI researcher. Defines the
        LLM's domain expertise, the features that predict outcomes in this
        niche, and the data sources it should look for."""

    @property
    @abc.abstractmethod
    def scope_definition(self) -> str:
        """Niche-specific in/out-of-scope statement used in the series
        classification prompt."""

    def data_freshness(self) -> float:
        """Unix timestamp of the freshest data this niche is operating on.
        Guardian halts the niche when this is too old. Default: now, which
        subclasses with real feeds should override."""
        import time
        return time.time()

    # ------------------------------------------------------- data richness
    # Sprint 6: the prioritizer asks the niche whether it can research a
    # market's subjects, rather than branching on the niche name itself
    # (Addendum D). A niche owns its own data-coverage check; the prioritizer
    # only consumes the resulting [0,1] score.
    def data_richness_for(self, market) -> float:
        """How well can this niche research ``market``? In [0,1]:
        both subjects covered → 1.0, one → 0.6, neither resolvable → 0.1.
        The base implementation resolves subjects from metadata and asks
        ``_subject_covered`` for each; niches with a concrete coverage check
        (a data-source listing, a cache) override ``_subject_covered``."""
        a, b = self.subjects_of(market)
        a_ok = bool(a) and self._subject_covered(a)
        b_ok = bool(b) and self._subject_covered(b)
        if a_ok and b_ok:
            return 1.0
        if a_ok or b_ok:
            return 0.6
        return 0.1

    def subjects_of(self, market) -> tuple[Optional[str], Optional[str]]:
        """The two primary participants the market is about, from metadata.
        Default tries the common subject-key pairs; override for exotic schemas."""
        meta = self._market_metadata(market)
        for a_key, b_key in self._SUBJECT_KEY_PAIRS:
            a, b = meta.get(a_key), meta.get(b_key)
            if a or b:
                return a, b
        return None, None

    def _subject_covered(self, subject) -> bool:
        """Whether a data source can cover ``subject``. Default: a named subject
        is assumed coverable (public feeds). Niches with a real listing/cache
        override this with an actual check."""
        return bool(subject)

    @staticmethod
    def _market_metadata(market) -> dict:
        """Extract a metadata dict from either a DiscoveredMarket (``.metadata``)
        or a venue Market (``.raw['metadata']``)."""
        meta = getattr(market, "metadata", None)
        if isinstance(meta, dict):
            return meta
        raw = getattr(market, "raw", {}) or {}
        return raw.get("metadata", {}) if isinstance(raw, dict) else {}
