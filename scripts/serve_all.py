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
the local dashboard uses). If EITHER subprocess exits — both are meant to run
forever — the supervisor tears the other down and exits non-zero, so Railway
restarts the whole container rather than leaving a half-alive service serving
stale data.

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


def main() -> int:
    port = os.environ.get("PORT", "8090")
    procs: dict[str, subprocess.Popen] = {}
    for name, argv in build_commands(port):
        procs[name] = subprocess.Popen(argv)
        print(f"[serve_all] started {name} (pid {procs[name].pid}): "
              f"{' '.join(argv)}", flush=True)

    def _forward(signum, _frame):
        # Railway sends SIGTERM on redeploy/stop — pass it to the children so
        # they shut down cleanly, then this supervisor's wait loop exits.
        for p in procs.values():
            p.send_signal(signum)
    signal.signal(signal.SIGTERM, _forward)
    signal.signal(signal.SIGINT, _forward)

    # Wait for the FIRST job to exit — whichever it is, the service is no longer
    # whole, so bring the rest down and let Railway restart the container.
    dead, code = None, 0
    while dead is None:
        for name, p in procs.items():
            rc = p.poll()
            if rc is not None:
                dead, code = name, rc
                break
        if dead is None:
            time.sleep(2.0)

    print(f"[serve_all] {dead} exited (code {code}); stopping the rest",
          flush=True)
    for name, p in procs.items():
        if name == dead or p.poll() is not None:
            continue
        p.terminate()
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()
    # Always non-zero: both jobs are meant to run forever, so ANY exit is a
    # restart signal to Railway (a clean exit 0 is still abnormal for a service).
    return code or 1


if __name__ == "__main__":
    sys.exit(main())
