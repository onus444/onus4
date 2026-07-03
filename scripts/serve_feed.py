"""Serve the public output_feed read route — the engine-side half of Parlay Bay.

Runs the read-only feed HTTP app (``output_feed.create_app``) over the engine's
market-memory database. This is the ONE network surface a consumer product reads;
it opens the DB ``mode=ro`` and has no write path, so it can never touch engine
state. Run it as its own long-lived process on the engine box, behind your
reverse proxy (TLS terminates there), pointed at the same memory DB the
orchestrator writes.

Usage:
    # dev (mock-free, against the live engine DB):
    ONUS4_MEMORY=onus4_memory.sqlite \\
        uvicorn scripts.serve_feed:app --host 127.0.0.1 --port 8090

    # or run this module directly (uses uvicorn if installed):
    python scripts/serve_feed.py --host 127.0.0.1 --port 8090

The consumer (Parlay Bay) sets ``FEED_BASE_URL`` to wherever your proxy exposes
this (e.g. https://feed.yourdomain.com) and fetches it server-side. Requires the
``dashboard`` extra (fastapi + uvicorn): ``pip install -e '.[dashboard]'``.
"""

from __future__ import annotations

import argparse
import os

from output_feed import create_app

# The module-level ASGI app, so `uvicorn scripts.serve_feed:app` works directly.
# ONUS4_MEMORY mirrors the orchestrator + dashboard (config.memory_path).
_MEMORY_PATH = os.environ.get("ONUS4_MEMORY", "onus4_memory.sqlite")
app = create_app(_MEMORY_PATH)


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve the output_feed route.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument("--memory", default=_MEMORY_PATH,
                        help="path to the engine market-memory SQLite DB")
    args = parser.parse_args()
    try:
        import uvicorn
    except ImportError:
        raise SystemExit("uvicorn not installed — `pip install -e '.[dashboard]'` "
                         "(or run: uvicorn scripts.serve_feed:app --port 8090)")
    uvicorn.run(create_app(args.memory), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
