"""A logging handler that mirrors WARNING+ records into ``recent_errors``.

Single responsibility: bridge the stdlib logging system to the market-memory
``recent_errors`` ring buffer so the /activity dashboard's errors/warnings stream
has a source. It owns nothing about *what* the errors mean — it serializes a log
record (severity, module, message, optional traceback) and hands it to
``MarketMemory.record_recent_error``, which enforces the ring-buffer cap.

Failure posture: ``emit`` swallows everything. A logging handler that raised (or
logged) on failure could crash the very thread it's trying to observe, or recurse
infinitely; this one degrades to a silent no-op instead.
"""

from __future__ import annotations

import logging


class RecentErrorLogHandler(logging.Handler):
    """Writes WARNING+ log records to the ``recent_errors`` table.

    Bound to a ``MarketMemory`` instance (the orchestrator's, shared across its
    threads — the store serializes writes under its own lock). Never raises."""

    def __init__(self, memory, max_rows: int = 1000) -> None:
        super().__init__(level=logging.WARNING)
        self._memory = memory
        self._max_rows = int(max_rows)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            severity = "error" if record.levelno >= logging.ERROR else "warning"
            context: dict = {}
            if record.exc_info:
                context["traceback"] = self.format(record)[:3000]
            self._memory.record_recent_error(
                severity=severity,
                module=record.name,
                message=record.getMessage(),
                context=context,
                max_rows=self._max_rows,
            )
        except Exception:  # noqa: BLE001 — logging must never crash a thread
            # Deliberately silent: re-raising or logging here would defeat the
            # purpose (and could recurse through the same handler).
            pass


def install_recent_error_logging(memory, max_rows: int = 1000
                                 ) -> RecentErrorLogHandler:
    """Attach a single ``RecentErrorLogHandler`` to the root logger (idempotent:
    a second call returns the already-installed handler rather than stacking a
    duplicate). Returns the handler so the caller can remove it on shutdown."""
    root = logging.getLogger()
    for h in root.handlers:
        if isinstance(h, RecentErrorLogHandler):
            return h
    handler = RecentErrorLogHandler(memory, max_rows=max_rows)
    root.addHandler(handler)
    return handler
