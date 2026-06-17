"""Process-liveness heartbeat.

Single responsibility: prove the OS process is still alive by invoking a writer
callback on a fixed cadence from a dedicated daemon thread — independent of the
work scheduler.

Why a separate thread: the main ``Scheduler`` runs every job (scan, audit, and
the synchronous pre-scheduler startup ritual) on ONE thread. Any long task — a
25-market AI startup ritual, a slow scan, a single hung API call — blocks that
thread and freezes every liveness signal it owns, so the dashboard shows a stale
pulse even though the bot is healthy. This heartbeat lives on its own thread so
"the process is up" never depends on the work thread being free.

It deliberately writes ONLY a liveness timestamp — never phase/progress state.
That keeps two signals distinct: this proves the process is alive, while the
orchestrator's phase heartbeat proves the work thread is *making progress*. A
genuinely hung work thread therefore still surfaces as a stale phase even while
this liveness pulse stays fresh.
"""

from __future__ import annotations

import logging
import threading
from typing import Callable, Optional

log = logging.getLogger(__name__)


class LivenessHeartbeat:
    """Calls ``write_fn`` immediately and then every ``interval`` seconds on a
    daemon thread until ``stop()``. A write failure is logged, never raised —
    liveness instrumentation must never crash the process it reports on."""

    def __init__(self, write_fn: Callable[[], None], *,
                 interval: float = 10.0, name: str = "liveness") -> None:
        self._write_fn = write_fn
        self._interval = max(0.5, float(interval))
        self._name = name
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._loop, name=self._name, daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        # Beat once immediately so liveness is fresh the instant the process
        # starts (before the ritual), then on the fixed cadence until stopped.
        while not self._stop.is_set():
            try:
                self._write_fn()
            except Exception:  # noqa: BLE001 — never crash the reported process
                log.exception("liveness heartbeat: write failed")
            self._stop.wait(self._interval)

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
