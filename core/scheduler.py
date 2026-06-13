"""Tiny interval scheduler.

Deliberately not APScheduler: onus4 needs exactly "run f() every N seconds,
never let one crashing job kill the loop, stop cleanly" — ~60 lines of
stdlib threading buys that without another dependency to version-pin. If
cron-style schedules become necessary, swap this class for APScheduler behind
the same three methods.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

log = logging.getLogger(__name__)


@dataclass
class _Job:
    name: str
    fn: Callable[[], None]
    interval: float
    next_run: float = field(default_factory=time.time)


class Scheduler:
    def __init__(self, tick: float = 1.0) -> None:
        self._jobs: list[_Job] = []
        self._tick = tick
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def every(self, seconds: float, fn: Callable[[], None],
              name: str = "", run_immediately: bool = True) -> None:
        job = _Job(name=name or fn.__name__, fn=fn, interval=seconds)
        if not run_immediately:
            job.next_run = time.time() + seconds
        self._jobs.append(job)

    def _loop(self) -> None:
        while not self._stop.is_set():
            now = time.time()
            for job in self._jobs:
                if now >= job.next_run:
                    job.next_run = now + job.interval
                    try:
                        job.fn()
                    except Exception:  # noqa: BLE001 — jobs must not kill the loop
                        log.exception("scheduler: job %s crashed", job.name)
            self._stop.wait(self._tick)

    def start(self, block: bool = True) -> None:
        if block:
            self._loop()
        else:
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
