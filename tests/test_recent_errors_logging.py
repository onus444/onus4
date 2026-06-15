"""recent_errors logging (Sprint 12 §A): WARNING+ records reach the table, the
ring buffer rotates, and the handler install is idempotent + crash-safe."""

from __future__ import annotations

import logging

from store.error_logging import (RecentErrorLogHandler,
                                  install_recent_error_logging)
from store.market_memory import MarketMemory


def test_warning_and_error_reach_table(tmp_path):
    m = MarketMemory(str(tmp_path / "m.sqlite"))
    handler = RecentErrorLogHandler(m, max_rows=1000)
    log = logging.getLogger("test.errlog.basic")
    log.addHandler(handler)
    log.setLevel(logging.DEBUG)
    try:
        log.info("this info is ignored")
        log.warning("a warning happened")
        log.error("an error happened")
    finally:
        log.removeHandler(handler)

    rows = m.get_recent_errors()
    by_msg = {r["message"]: r["severity"] for r in rows}
    assert "this info is ignored" not in by_msg     # below WARNING
    assert by_msg.get("a warning happened") == "warning"
    assert by_msg.get("an error happened") == "error"
    # module is captured from the logger name.
    assert any(r["module"] == "test.errlog.basic" for r in rows)
    m.close()


def test_ring_buffer_rotation(tmp_path):
    m = MarketMemory(str(tmp_path / "m.sqlite"))
    for i in range(25):
        m.record_recent_error("warning", "mod", f"msg {i}", max_rows=10)
    rows = m.get_recent_errors(limit=1000)
    assert len(rows) == 10                          # capped
    messages = [r["message"] for r in rows]
    assert "msg 24" in messages                     # newest kept
    assert "msg 0" not in messages                  # oldest rotated out
    m.close()


def test_exc_info_captured_in_context(tmp_path):
    m = MarketMemory(str(tmp_path / "m.sqlite"))
    handler = RecentErrorLogHandler(m)
    log = logging.getLogger("test.errlog.exc")
    log.addHandler(handler)
    try:
        try:
            raise ValueError("boom")
        except ValueError:
            log.exception("caught it")
    finally:
        log.removeHandler(handler)
    rows = m.get_recent_errors()
    assert rows
    assert "boom" in (rows[0]["context"].get("traceback") or "")
    m.close()


def test_install_is_idempotent(tmp_path):
    m = MarketMemory(str(tmp_path / "m.sqlite"))
    h1 = install_recent_error_logging(m)
    h2 = install_recent_error_logging(m)
    try:
        assert h1 is h2                             # no duplicate handler
        assert h1 in logging.getLogger().handlers
    finally:
        logging.getLogger().removeHandler(h1)
    m.close()


def test_emit_never_raises_on_bad_memory():
    # A handler whose store is broken must degrade to a silent no-op, never
    # crash the thread it's observing.
    class _Broken:
        def record_recent_error(self, *a, **k):
            raise RuntimeError("db gone")

    handler = RecentErrorLogHandler(_Broken())
    record = logging.LogRecord("x", logging.ERROR, __file__, 1, "msg", (), None)
    handler.emit(record)  # must not raise
