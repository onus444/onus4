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
    """One prediction-market domain (chess, esports, ...)."""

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

    def data_freshness(self) -> float:
        """Unix timestamp of the freshest data this niche is operating on.
        Guardian halts the niche when this is too old. Default: now, which
        subclasses with real feeds should override."""
        import time
        return time.time()
