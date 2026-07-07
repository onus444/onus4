"""output_feed — the publication contract between the onus4 engine and any
consumer product (Parlay Bay).

THE architectural boundary: a consumer never imports an onus4 internal module —
it reads only what this package publishes (the durable ``output_feed_angles``
table and the ``output_feed_v1`` system_state snapshot). The engine pushes;
there is no write path from a consumer. See README.md for the v1 contract.
"""

from output_feed.schema import DISCLAIMER, FEED_VERSION
from output_feed.publisher import (FEED_STATE_KEY, invalidate_game_angles,
                                   publish_feed_snapshot, publish_game_angles,
                                   publish_results)
from output_feed.reader import build_feed
from output_feed.store import FeedReadStore

__all__ = ["DISCLAIMER", "FEED_VERSION", "FEED_STATE_KEY", "build_feed",
           "publish_feed_snapshot", "publish_game_angles", "publish_results",
           "invalidate_game_angles", "FeedReadStore", "create_app"]


def create_app(memory_db_path: str, api_key: str | None = None):
    """Lazy factory for the public read-only feed app (imports FastAPI only when
    called) — the network seam a consumer product reads. ``api_key`` (or the
    ``OUTPUT_FEED_API_KEY`` env var) guards every route but /health. See
    output_feed.server."""
    from output_feed.server import create_app as _create_app
    return _create_app(memory_db_path, api_key=api_key)
