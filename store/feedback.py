"""Feedback loop: periodic recalibration + drifting-source flagging.

Recalibration uses Platt-style logistic scaling fit on settled predictions:
    adjusted = sigmoid(a · logit(p) + b)
fit by a tiny gradient descent on log loss (no scipy dependency for two
parameters). The mapping is handed to the QuantEngine so future predictions
get corrected without touching niche model code — and the *raw* model stays
backtestable, because recalibration is logged in the prediction rationale.

Conservatism: we only emit a recalibrator when there are enough settled
samples AND the recalibrated log loss beats the raw log loss in-sample by a
margin. Recalibrating on noise makes calibration worse, not better.
"""

from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass

from config import cfg_get
from store.calibration import log_loss
from store.ledger import Ledger

log = logging.getLogger(__name__)

MIN_SAMPLES = 30
REQUIRED_IMPROVEMENT = 0.005    # nats of log loss


def _logit(p: float) -> float:
    p = min(max(p, 1e-6), 1 - 1e-6)
    return math.log(p / (1 - p))


def _sigmoid(x: float) -> float:
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    e = math.exp(x)
    return e / (1.0 + e)


@dataclass
class PlattMap:
    a: float
    b: float
    fitted_on: int
    fitted_at: float

    def __call__(self, p: float) -> float:
        return _sigmoid(self.a * _logit(p) + self.b)


def fit_platt(pairs: list[tuple[float, int]], iters: int = 2000,
              lr: float = 0.05) -> PlattMap:
    a, b = 1.0, 0.0
    n = len(pairs)
    xs = [_logit(p) for p, _ in pairs]
    ys = [y for _, y in pairs]
    for _ in range(iters):
        ga = gb = 0.0
        for x, y in zip(xs, ys):
            q = _sigmoid(a * x + b)
            ga += (q - y) * x
            gb += (q - y)
        a -= lr * ga / n
        b -= lr * gb / n
    return PlattMap(a=a, b=b, fitted_on=n, fitted_at=time.time())


class FeedbackLoop:
    def __init__(self, ledger: Ledger, config) -> None:
        self.ledger = ledger
        self.config = config

    def recalibrate_niche(self, niche: str) -> PlattMap | None:
        """Fit and validate a recalibration map for one niche's RAW quant
        probabilities. Returns None when there's no defensible improvement."""
        rows = self.ledger.settled_predictions(niche=niche)
        pairs = [(r["quant_prob"], r["outcome_yes"]) for r in rows]
        if len(pairs) < MIN_SAMPLES:
            log.info("feedback: %s has %d settled samples (<%d), skipping",
                     niche, len(pairs), MIN_SAMPLES)
            return None
        platt = fit_platt(pairs)
        raw_ll = log_loss(pairs)
        adj_ll = log_loss([(platt(p), y) for p, y in pairs])
        if raw_ll is None or adj_ll is None or raw_ll - adj_ll < REQUIRED_IMPROVEMENT:
            log.info("feedback: %s recalibration not worth it "
                     "(raw=%.4f adj=%.4f)", niche, raw_ll or -1, adj_ll or -1)
            return None
        log.info("feedback: %s recalibrated a=%.3f b=%.3f "
                 "(log loss %.4f → %.4f, n=%d)",
                 niche, platt.a, platt.b, raw_ll, adj_ll, platt.fitted_on)
        return platt

    def check_sources(self, sources: dict) -> list[str]:
        """Run health checks on all sources, persist results, and return the
        names of sources that look unreliable (down, or degraded)."""
        flagged = []
        for name, source in sources.items():
            health = source.health_check()
            self.ledger.record_source_health(health)
            if not health.healthy:
                flagged.append(name)
                log.warning("feedback: source %s UNHEALTHY: %s", name, health.detail)
            elif health.detail:
                log.info("feedback: source %s degraded: %s", name, health.detail)
        return flagged

    def run(self, quant_engine, niches: dict) -> None:
        """One full feedback pass: recalibrate every niche + health-check
        every source. Wired to the scheduler by the orchestrator."""
        for name in niches:
            platt = self.recalibrate_niche(name)
            if platt is not None:
                quant_engine.set_recalibrator(name, platt)
        from data_sources import all_sources
        self.check_sources(all_sources())
