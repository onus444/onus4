"""The Railway single-service supervisor: builds the two-job command set and,
end to end, restarts (exits non-zero) the moment either job dies."""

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


def test_supervisor_exits_nonzero_when_a_job_dies(monkeypatch):
    # Both jobs are meant to run forever; if either exits, the supervisor must
    # tear the other down and return non-zero so Railway restarts the container.
    class _FakeProc:
        def __init__(self, argv):
            self.argv = argv
            self.pid = 1
            # The "scanner" dies immediately with code 3; the "feed" stays up.
            self._alive = "output_feed" in argv
            self.terminated = False

        def poll(self):
            return None if self._alive else 3

        def send_signal(self, *_):
            pass

        def terminate(self):
            self.terminated = True
            self._alive = False

        def wait(self, timeout=None):
            return 0

        def kill(self):
            self._alive = False

    made: list[_FakeProc] = []

    def _popen(argv, *a, **k):
        p = _FakeProc(argv)
        made.append(p)
        return p

    monkeypatch.setattr(serve_all.subprocess, "Popen", _popen)
    monkeypatch.setattr(serve_all.signal, "signal", lambda *a, **k: None)
    monkeypatch.setattr(serve_all.time, "sleep", lambda *_: None)
    monkeypatch.setattr(serve_all.os, "environ", {"PORT": "9999"})

    code = serve_all.main()
    assert code == 3                       # propagates the dead job's code
    feed = next(p for p in made if "output_feed" in p.argv)
    assert feed.terminated is True         # the survivor was torn down
