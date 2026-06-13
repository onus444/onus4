"""Quant engine: runs the per-niche base model with validation + recalibration.

Deliberately thin — the model lives in the niche (plugin boundary), and this
layer adds the cross-cutting pieces: output validation, timing, and applying
the feedback layer's recalibration mapping so model improvements driven by
realized outcomes don't require touching niche code.
"""

from __future__ import annotations

import logging
import time
from typing import Callable, Optional

from engine.prediction import Prediction
from niches.base import Niche
from venues.base import Market

log = logging.getLogger(__name__)

# A recalibration map takes a raw model probability and returns an adjusted
# one (e.g. Platt scaling fit by store/feedback.py).
RecalibrationFn = Callable[[float], float]


class QuantEngine:
    def __init__(self) -> None:
        self._recalibrators: dict[str, RecalibrationFn] = {}

    def set_recalibrator(self, niche_name: str, fn: RecalibrationFn) -> None:
        self._recalibrators[niche_name] = fn

    def predict(self, niche: Niche, market: Market) -> Optional[Prediction]:
        start = time.time()
        try:
            prediction = niche.predict(market)
        except Exception:  # noqa: BLE001 — one bad market must not stop a scan
            log.exception("quant: %s.predict crashed on %s", niche.name,
                          market.market_id)
            return None
        if prediction is None:
            return None

        recal = self._recalibrators.get(niche.name)
        if recal is not None:
            raw = prediction.quant_prob
            adjusted = min(max(recal(raw), 1e-4), 1 - 1e-4)
            if abs(adjusted - raw) > 1e-9:
                prediction.quant_prob = adjusted
                prediction.final_prob = adjusted
                prediction.rationale += (
                    f" | recalibrated {raw:.3f}→{adjusted:.3f}"
                )

        elapsed_ms = (time.time() - start) * 1000
        log.info("quant: %s %s p=%.3f conf=%.2f (%.0fms)",
                 niche.name, market.market_id, prediction.final_prob,
                 prediction.confidence, elapsed_ms)
        return prediction
