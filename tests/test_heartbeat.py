"""LivenessHeartbeat: the dedicated daemon-thread process-liveness pulse.

It must beat immediately, keep beating on its interval, survive a writer that
raises, and stop cleanly.
"""

import threading
import time

from core.heartbeat import LivenessHeartbeat


def test_beats_immediately_and_repeatedly():
    calls = []
    hb = LivenessHeartbeat(lambda: calls.append(time.time()), interval=0.5)
    hb.start()
    try:
        # First beat is synchronous-ish (fires on thread start, no initial wait).
        time.sleep(0.1)
        assert len(calls) >= 1
        time.sleep(0.7)
        assert len(calls) >= 2  # at least one more after the interval
    finally:
        hb.stop()


def test_writer_exception_does_not_kill_the_thread():
    calls = []

    def boom():
        calls.append(1)
        raise RuntimeError("write failed")

    hb = LivenessHeartbeat(boom, interval=0.3)
    hb.start()
    try:
        time.sleep(0.8)
        # Kept beating despite every write raising.
        assert len(calls) >= 2
    finally:
        hb.stop()


def test_stop_is_clean_and_idempotent():
    hb = LivenessHeartbeat(lambda: None, interval=0.3)
    hb.start()
    hb.stop()
    hb.stop()  # second stop must not raise
    # No lingering non-daemon thread keeps the process alive.
    assert all(t.name != "liveness" or not t.is_alive()
               for t in threading.enumerate())


def test_start_twice_uses_one_thread():
    hb = LivenessHeartbeat(lambda: None, interval=0.3)
    hb.start()
    first = hb._thread
    hb.start()
    try:
        assert hb._thread is first  # idempotent start, no duplicate thread
    finally:
        hb.stop()
