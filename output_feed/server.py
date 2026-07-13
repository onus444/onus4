"""The public read-only feed route — the ONE network seam a consumer reads.

Single responsibility: expose the frozen ``output_feed`` contract over HTTP so a
separate consumer product (Parlay Bay) can read it without touching engine code
or the engine database directly. Read-only by construction (``FeedReadStore``
opens the DB ``mode=ro``); there is no write path. A tiny FastAPI app, deployed
as its own process on the engine box behind the operator's reverse proxy.

Endpoints (contract v1 — see ``output_feed/CONTRACT.md``):
  * ``GET /feed``                      → the current ``output_feed_v1`` document
  * ``GET /games/{game_pk}/angles``    → one game's published angles (the paid
                                         token-unlock unit; the permanent record)
  * ``GET /games/{game_pk}/results``   → one game's settled receipts (permanent)
  * ``GET /marketing/run``             → ADMIN: leave a signal file asking the
                                         scanner to post an on-demand marketing
                                         batch (the feed writes only this file,
                                         never the engine DB)
  * ``GET /health``                    → liveness + feed freshness (always open)

Auth: the PAID content (angles) must not be freely fetchable, or the consumer's
paywall means nothing. When ``OUTPUT_FEED_API_KEY`` is configured, every route
except ``/health`` requires a matching ``X-API-Key`` header (which only the
consumer's server knows). Left unset — local/mock development — the app is open,
so ``npm run dev`` against a dev instance still works with no secret. Entitlement
(which user paid for which game) stays the consumer's job; this key only stops
the world from scraping the engine directly around the paywall.

FastAPI is an optional dependency (the ``dashboard`` extra); this module imports
it lazily inside ``create_app`` so the rest of ``output_feed`` stays importable
without it.
"""

from __future__ import annotations

import hmac
import os
from typing import Optional

from output_feed.schema import DISCLAIMER
from output_feed.store import FeedReadStore


def create_app(memory_db_path: str, api_key: Optional[str] = None):
    """Build the read-only feed FastAPI app over the engine's memory DB.

    ``memory_db_path`` is the path to the engine's market-memory SQLite file; the
    app opens it read-only per request. ``api_key`` (or, by default, the
    ``OUTPUT_FEED_API_KEY`` env var) protects every route but ``/health`` — the
    consumer sends it as ``X-API-Key``. CORS is left to the deploying reverse
    proxy / the consumer's server-side fetch."""
    from fastapi import Depends, FastAPI, Header, HTTPException
    from fastapi.responses import JSONResponse

    if api_key is None:
        api_key = os.environ.get("OUTPUT_FEED_API_KEY") or None

    store = FeedReadStore(memory_db_path)
    app = FastAPI(title="onus4 output_feed", version="1",
                  description="Read-only published-angle feed (contract v1).")

    def require_key(x_api_key: Optional[str] = Header(default=None,
                                                     alias="X-API-Key")) -> None:
        """Reject a request missing/mismatching the configured key. A no-op when
        no key is configured (open dev instance). Constant-time compare so the
        check can't be timing-probed."""
        if not api_key:
            return
        if x_api_key is None or not hmac.compare_digest(str(x_api_key), api_key):
            raise HTTPException(status_code=401,
                                detail="missing or invalid X-API-Key")

    guarded = [Depends(require_key)]

    @app.get("/feed", dependencies=guarded)
    def feed(sport: str = "mlb") -> dict:
        """The full current feed document for one sport (free + paid surfaces;
        the consumer gates the paid ``angles`` by entitlement). ``?sport=``
        selects the sport; the default is MLB, so the pre-multi-sport consumer
        call is unchanged."""
        return store.snapshot(sport=str(sport or "mlb").lower())

    @app.get("/games/{game_pk}/angles", dependencies=guarded)
    def game_angles(game_pk: int) -> dict:
        """One game's published angles — the token-unlock unit, and the permanent
        per-game record served for ANY previously-published game_pk forever
        (reads the durable append-only store, not the rolling /feed window). 404
        only when the game never had published angles."""
        angles = store.angles_for_game(game_pk)
        if not angles:
            raise HTTPException(status_code=404,
                                detail="no published angles for this game")
        return {"game_pk": game_pk, "disclaimer": DISCLAIMER, "angles": angles}

    @app.get("/games/{game_pk}/results", dependencies=guarded)
    def game_results(game_pk: int) -> dict:
        """One game's settled receipts — projected vs actual + the accuracy
        note, keyed by the same angle_id the consumer holds. The permanent
        per-game record (durable store): available for any published game_pk
        forever. An empty list is meaningful (not settled yet) → 200, not 404."""
        return {"game_pk": game_pk, "disclaimer": DISCLAIMER,
                "results": store.results_for_game(game_pk)}

    @app.get("/marketing/run")
    def marketing_run(key: Optional[str] = None) -> dict:
        """ADMIN trigger (phone-friendly): drop a signal file asking the scanner
        to post an on-demand marketing batch for the games about to start. The
        feed never touches the DB — it only leaves the note; the writer scanner
        does the work on its next scan. Auth by ``?key=`` query param (so a phone
        browser can hit it) matching ``OUTPUT_FEED_API_KEY``; open when unset."""
        if api_key and (key is None
                        or not hmac.compare_digest(str(key), api_key)):
            raise HTTPException(status_code=401, detail="missing or invalid key")
        from output_feed.signals import request_marketing_run
        request_marketing_run(memory_db_path)
        return {"ok": True, "message": (
            "🧁 Baking your batch — the picks for the games starting soon will "
            "hit your Discord channel within a few minutes. Tap again anytime; "
            "already-posted picks won't repeat.")}

    @app.get("/health")
    def health() -> JSONResponse:
        """Liveness + feed freshness (the snapshot's generated_at), so the
        consumer can show a 'last updated' and detect a stalled engine. Always
        open (no key) so uptime probes and the reverse proxy can reach it."""
        snap = store.snapshot()
        return JSONResponse({
            "ok": True,
            "feed_version": snap.get("feed_version"),
            "generated_at": snap.get("generated_at"),
            "n_games": len(snap.get("games") or []),
        })

    return app
