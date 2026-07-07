"""Run BOTH onus4 jobs in one container — the Railway (single-service) entrypoint.

Railway attaches a persistent volume to exactly ONE service, and onus4's two
long-lived jobs must share the same SQLite DB on that volume:

  * the SCANNER (``python cli.py run``) — the WRITER. Scans every ~5 min, builds
    and publishes angles, settles finished games, grades closing lines. This is
    what keeps the DB (and the output_feed snapshot + durable per-game tables)
    fresh; without it the feed serves stale/empty data.
  * the FEED (``python -m output_feed``) — the read-only WEB server that binds
    0.0.0.0:$PORT and serves /feed, /games/{pk}/angles, /games/{pk}/results,
    /health.

They run as two subprocesses of this one supervisor, communicating only through
the WAL-mode SQLite file (the same concurrent writer + read-only reader pattern
the local dashboard uses).

Supervision policy — routine restarts must NOT look like crashes:
  * A SIGTERM/SIGINT (Railway's routine redeploy/stop) is a GRACEFUL shutdown:
    the signal is forwarded to both children, they're reaped, and the supervisor
    exits 0. Railway sees a clean stop, not a crash.
  * An UNEXPECTED child exit (a hiccup while running, not during a signal) is
    survived by restarting JUST that child — a single job dying no longer tears
    the whole service down.
  * Only a genuine crash-LOOP (a child dying repeatedly, faster than
    MAX_RESTARTS within RESTART_WINDOW) gives up with a non-zero exit, so Railway
    recycles the whole container instead of the supervisor spinning forever.

The persistent volume is untouched by any of this: children are signalled/reaped,
never the disk; the SQLite file at ONUS4_MEMORY survives every restart (that is
what makes 'buy once, own forever' real).

Both subprocesses inherit the environment, so set on the Railway service:
  * ONUS4_MEMORY=/data/onus4_memory.sqlite   (the persistent volume path)
  * ONUS4_LEDGER=/data/onus4_ledger.sqlite
  * OUTPUT_FEED_API_KEY=<shared secret>      (the paywall gate; /health stays open)
  * THE_ODDS_API_KEY=<key>                    (consensus + closing-line grading)
Railway injects $PORT; the feed binds it automatically here.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time

# Crash-loop guard: if a child dies more than MAX_RESTARTS times within
# RESTART_WINDOW seconds, stop nursing it and let Railway restart the whole
# container — that's a persistent failure, not a routine hiccup.
MAX_RESTARTS = 5
RESTART_WINDOW = 60.0
POLL_SECONDS = 2.0


def build_commands(port, python: str | None = None) -> list[tuple[str, list[str]]]:
    """The two long-lived jobs as ``(name, argv)`` — pure, so it's unit-testable.
    The feed binds 0.0.0.0:$PORT (Railway routes to that); both read the DB path
    from ONUS4_MEMORY in the inherited environment."""
    python = python or sys.executable
    return [
        ("scanner", [python, "cli.py", "run"]),
        ("feed", [python, "-m", "output_feed",
                  "--host", "0.0.0.0", "--port", str(port)]),
    ]


def _spawn(name: str, argv: list[str]) -> subprocess.Popen:
    p = subprocess.Popen(argv)
    print(f"[serve_all] started {name} (pid {p.pid}): {' '.join(argv)}",
          flush=True)
    return p


def main() -> int:
    port = os.environ.get("PORT", "8090")
    commands = dict(build_commands(port))
    procs: dict[str, subprocess.Popen] = {
        name: _spawn(name, argv) for name, argv in commands.items()}

    # Set by the signal handler so the supervision loop can tell a routine,
    # signal-initiated stop apart from an unexpected child death.
    state = {"shutting_down": False}

    def _on_signal(signum, _frame):
        # Railway sends SIGTERM on redeploy/stop (SIGINT locally). Treat it as a
        # GRACEFUL stop: mark shutdown, forward to the children so they exit
        # cleanly, and let the loop reap them and return 0 — no false crash.
        if not state["shutting_down"]:
            print(f"[serve_all] signal {signum} received — graceful shutdown",
                  flush=True)
        state["shutting_down"] = True
        for p in procs.values():
            try:
                p.send_signal(signum)
            except (ProcessLookupError, OSError):
                pass                     # already gone — nothing to signal

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    restarts: dict[str, list[float]] = {name: [] for name in procs}

    # Supervision loop: nurse the children while running. A signal flips
    # shutting_down and drops us out to the graceful drain below.
    while not state["shutting_down"]:
        for name, p in list(procs.items()):
            if p.poll() is None:
                continue                 # still running
            if state["shutting_down"]:
                break                    # dying because we signalled it — expected
            rc = p.returncode
            # Unexpected exit → restart JUST this child, unless it's crash-looping.
            now = time.time()
            hist = [t for t in restarts[name] if now - t <= RESTART_WINDOW]
            hist.append(now)
            restarts[name] = hist
            if len(hist) > MAX_RESTARTS:
                print(f"[serve_all] {name} exited (code {rc}) and is crash-looping "
                      f"(>{MAX_RESTARTS} in {int(RESTART_WINDOW)}s); giving up so "
                      f"Railway recycles the container", flush=True)
                _teardown(procs)
                return 1
            print(f"[serve_all] {name} exited unexpectedly (code {rc}); "
                  f"restarting it", flush=True)
            procs[name] = _spawn(name, commands[name])
        time.sleep(POLL_SECONDS)

    # Graceful shutdown: the children were already signalled by the handler;
    # reap them (kill any straggler) and exit 0 — a clean stop, not a crash.
    _teardown(procs)
    print("[serve_all] graceful shutdown complete", flush=True)
    return 0


def _teardown(procs: dict[str, subprocess.Popen]) -> None:
    """Stop and reap every still-running child: terminate, wait briefly, kill a
    straggler. Idempotent — a child that already exited is skipped."""
    for p in procs.values():
        if p.poll() is not None:
            continue
        try:
            p.terminate()
        except (ProcessLookupError, OSError):
            continue
    for p in procs.values():
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()
        except (ProcessLookupError, OSError):
            pass


if __name__ == "__main__":
    sys.exit(main())
