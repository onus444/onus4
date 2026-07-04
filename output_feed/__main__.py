"""Run the public read-only feed route — ``python -m output_feed``.

The entrypoint the ``output_feed`` package owns for serving its own contract: it
builds the read-only app (``create_app``) over the engine's market-memory DB and
runs it under uvicorn. Kept inside the package (not a loose script) so everything
about the feed — the schema, the durable store, the reader, the HTTP route, and
how to run it — lives in one self-contained, portable place.

This is the ONE network surface a consumer product (Parlay Bay) reads. It opens
the DB ``mode=ro`` and has no write path, so it can never touch engine state. Run
it as its own long-lived process on the engine box, behind a reverse proxy that
terminates TLS, pointed at the same memory DB the orchestrator writes.

    # against the live engine DB (ONUS4_MEMORY mirrors the orchestrator/dashboard):
    ONUS4_MEMORY=onus4_memory.sqlite python -m output_feed --port 8090

    # or, after `pip install -e '.[dashboard]'`, the console command:
    onus4-feed --port 8090

Set ``OUTPUT_FEED_API_KEY`` to require an ``X-API-Key`` header on every route but
``/health`` — the shared secret the consumer sends so the paid angles can't be
fetched around its paywall. Left unset, the app is open (local/mock dev).

Requires the ``dashboard`` extra (fastapi + uvicorn): ``pip install -e '.[dashboard]'``.
"""

from __future__ import annotations

import argparse
import os

from output_feed import create_app


def main() -> None:
    """Parse host/port/memory and serve the feed under uvicorn."""
    parser = argparse.ArgumentParser(
        prog="python -m output_feed",
        description="Serve the read-only output_feed route (contract v1).")
    parser.add_argument(
        "--host", default=os.environ.get("OUTPUT_FEED_HOST", "127.0.0.1"),
        help="bind host (default 127.0.0.1 — put a reverse proxy in front)")
    parser.add_argument(
        "--port", type=int,
        default=int(os.environ.get("OUTPUT_FEED_PORT", "8090")),
        help="bind port (default 8090)")
    parser.add_argument(
        "--memory", default=os.environ.get("ONUS4_MEMORY", "onus4_memory.sqlite"),
        help="path to the engine market-memory SQLite DB (opened read-only)")
    args = parser.parse_args()
    try:
        import uvicorn
    except ImportError:  # pragma: no cover - depends on the optional extra
        raise SystemExit(
            "uvicorn not installed — run `pip install -e '.[dashboard]'`")
    uvicorn.run(create_app(args.memory), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
