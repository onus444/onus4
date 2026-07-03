"""The public read-only feed route — the ONE network seam a consumer reads.

Single responsibility: expose the frozen ``output_feed`` contract over HTTP so a
separate consumer product (Parlay Bay) can read it without touching engine code
or the engine database directly. Read-only by construction (``FeedReadStore``
opens the DB ``mode=ro``); there is no write path. A tiny FastAPI app, deployed
as its own process on the engine box behind the operator's reverse proxy.

Endpoints (contract v1 — see ``output_feed/CONTRACT.md``):
  * ``GET /feed``                      → the current ``output_feed_v1`` document
  * ``GET /games/{game_pk}/angles``    → one game's published angles (the paid
                                         token-unlock unit)
  * ``GET /health``                    → liveness + feed freshness

FastAPI is an optional dependency (the ``dashboard`` extra); this module imports
it lazily inside ``create_app`` so the rest of ``output_feed`` stays importable
without it.
"""

from __future__ import annotations

from output_feed.schema import DISCLAIMER
from output_feed.store import FeedReadStore


def create_app(memory_db_path: str):
    """Build the read-only feed FastAPI app over the engine's memory DB.

    ``memory_db_path`` is the path to the engine's market-memory SQLite file; the
    app opens it read-only per request. CORS is left to the deploying reverse
    proxy / the consumer's server-side fetch (the feed is public, non-secret)."""
    from fastapi import FastAPI, HTTPException
    from fastapi.responses import JSONResponse

    store = FeedReadStore(memory_db_path)
    app = FastAPI(title="onus4 output_feed", version="1",
                  description="Read-only published-angle feed (contract v1).")

    @app.get("/feed")
    def feed() -> dict:
        """The full current feed document (free + paid surfaces; the consumer
        gates the paid ``angles`` by entitlement)."""
        return store.snapshot()

    @app.get("/games/{game_pk}/angles")
    def game_angles(game_pk: int) -> dict:
        """One game's published angles — the token-unlock unit. 404 when the game
        has no published angles (not yet built, or off-slate)."""
        angles = store.angles_for_game(game_pk)
        if not angles:
            raise HTTPException(status_code=404,
                                detail="no published angles for this game")
        return {"game_pk": game_pk, "disclaimer": DISCLAIMER, "angles": angles}

    @app.get("/games/{game_pk}/results")
    def game_results(game_pk: int) -> dict:
        """One game's settled receipts — projected vs actual + the accuracy
        note, keyed by the same angle_id the consumer holds. An empty list is
        meaningful (game not settled yet), so this is a 200, not a 404."""
        return {"game_pk": game_pk, "disclaimer": DISCLAIMER,
                "results": store.results_for_game(game_pk)}

    @app.get("/health")
    def health() -> JSONResponse:
        """Liveness + feed freshness (the snapshot's generated_at), so the
        consumer can show a 'last updated' and detect a stalled engine."""
        snap = store.snapshot()
        return JSONResponse({
            "ok": True,
            "feed_version": snap.get("feed_version"),
            "generated_at": snap.get("generated_at"),
            "n_games": len(snap.get("games") or []),
        })

    return app
