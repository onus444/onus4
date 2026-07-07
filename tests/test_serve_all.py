"""The Railway single-service supervisor: builds the two-job command set, treats
a SIGTERM as a graceful exit-0 stop (no false crash), restarts a child that dies
unexpectedly, and only gives up (non-zero) when a child crash-loops."""

import signal
import sys

import scripts.serve_all as serve_all


def test_build_commands_shape():
    scanner, feed = serve_all.build_commands("8080", python="py")
    assert scanner == ("scanner", ["py", "cli.py", "run"])
    name, argv = feed
    assert name == "feed"
    # The feed MUST bind 0.0.0.0:$PORT (Railway routes to the injected port),
    # never a hardcoded 127.0.0.1:8090.
    assert argv[:3] == ["py", "-m", "output_feed"]
    assert "--host" in argv and argv[argv.index("--host") + 1] == "0.0.0.0"
    assert "--port" in argv and argv[argv.index("--port") + 1] == "8080"


def test_defaults_to_this_interpreter():
    scanner, _ = serve_all.build_commands("1")
    assert scanner[1][0] == sys.executable


class _FakeProc:
    """A child process stand-in whose liveness the test scripts control."""

    _next_pid = 100

    def __init__(self, argv):
        self.argv = argv
        self.is_scanner = "output_feed" not in argv
        _FakeProc._next_pid += 1
        self.pid = _FakeProc._next_pid
        self.signals: list = []
        self.terminated = False
        self.killed = False
        self._alive = True
        self.returncode = None

    def die(self, code):
        self._alive = False
        self.returncode = code

    def poll(self):
        return None if self._alive else self.returncode

    def send_signal(self, signum):
        self.signals.append(signum)
        self.die(-signum)                # a signalled child stops

    def terminate(self):
        self.terminated = True
        if self._alive:
            self.die(-signal.SIGTERM)

    def wait(self, timeout=None):
        return self.returncode or 0

    def kill(self):
        self.killed = True
        self.die(-signal.SIGKILL)


def _install(monkeypatch, popen, sleep, handlers=None):
    """Wire the fakes: our Popen + no real signal registration, capturing each
    registered handler into ``handlers`` (the SAME dict a test's sleep closure
    reads, so a fired signal reaches ``main``); drive the loop via ``sleep``."""
    handlers = {} if handlers is None else handlers
    monkeypatch.setattr(serve_all.subprocess, "Popen", popen)
    monkeypatch.setattr(serve_all.signal, "signal",
                        lambda sig, fn: handlers.__setitem__(sig, fn))
    monkeypatch.setattr(serve_all.time, "sleep", sleep)
    monkeypatch.setattr(serve_all.os, "environ", {"PORT": "9999"})
    return handlers


def test_sigterm_is_a_graceful_exit_zero(monkeypatch):
    # A routine SIGTERM (Railway redeploy) must exit 0 — a clean stop, not a
    # crash — after forwarding the signal to and reaping both children.
    made: list[_FakeProc] = []
    handlers: dict = {}

    def _popen(argv):
        p = _FakeProc(argv)
        made.append(p)
        return p

    def _sleep(_):
        # Simulate Railway's SIGTERM arriving while the service is healthy.
        handlers[signal.SIGTERM](signal.SIGTERM, None)

    _install(monkeypatch, _popen, _sleep, handlers)

    code = serve_all.main()
    assert code == 0                                  # clean stop
    assert len(made) == 2                             # no restarts happened
    assert all(signal.SIGTERM in p.signals for p in made)   # both told to stop


def test_unexpected_child_exit_restarts_just_that_child(monkeypatch):
    # The scanner dies once while running; the supervisor restarts ONLY it (the
    # feed keeps running) and stays up — a hiccup is not a whole-service teardown.
    made: list[_FakeProc] = []
    handlers: dict = {}

    def _popen(argv):
        p = _FakeProc(argv)
        # The FIRST scanner is already dead (a one-off hiccup); its replacement
        # and the feed stay alive.
        if p.is_scanner and sum(1 for m in made if m.is_scanner) == 0:
            p.die(3)
        made.append(p)
        return p

    ticks = {"n": 0}

    def _sleep(_):
        ticks["n"] += 1
        if ticks["n"] >= 2:                # after the restart, end via SIGTERM
            handlers[signal.SIGTERM](signal.SIGTERM, None)

    _install(monkeypatch, _popen, _sleep, handlers)

    code = serve_all.main()
    assert code == 0                                  # still a clean stop
    scanners = [m for m in made if m.is_scanner]
    assert len(scanners) == 2                         # the dead one was replaced
    assert scanners[1]._alive is False                # (torn down at shutdown)


def test_crash_looping_child_gives_up_nonzero(monkeypatch):
    # A child that dies every time it's restarted, faster than the window, is a
    # persistent failure: give up non-zero so Railway recycles the container
    # instead of the supervisor spinning forever.
    made: list[_FakeProc] = []

    def _popen(argv):
        p = _FakeProc(argv)
        if p.is_scanner:
            p.die(3)                       # scanner is dead-on-arrival, always
        made.append(p)
        return p

    _install(monkeypatch, _popen, lambda _: None)
    # Freeze time so every restart lands inside RESTART_WINDOW.
    monkeypatch.setattr(serve_all.time, "time", lambda: 1000.0)

    code = serve_all.main()
    assert code == 1                                  # gave up → Railway recycles
    scanners = [m for m in made if m.is_scanner]
    assert len(scanners) == serve_all.MAX_RESTARTS + 1   # tried, then bailed
