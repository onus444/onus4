"""File-based admin signals between the two Railway subprocesses.

Single responsibility: a tiny, dependency-free (stdlib only) seam so the READ-
ONLY feed server can ask the WRITER scanner to do something, without the feed
touching the engine database. Today that's the on-demand marketing trigger: the
feed drops a trigger file on the shared volume; the scanner consumes it on its
next scan and runs the marketing pack. The feed never writes the DB — only this
small signal file — so its read-only guarantee holds.

Both subprocesses resolve the SAME path from the shared ``ONUS4_MEMORY`` env var
(the DB on the persistent volume), so the file lands beside the database that
both already share.
"""

from __future__ import annotations

import os
import time

TRIGGER_FILENAME = "marketing_ondemand.trigger"


def marketing_run_trigger_path(memory_db_path: str | None = None) -> str:
    """The shared trigger-file path — beside the engine DB on the volume. Prefers
    ``ONUS4_MEMORY`` (what both subprocesses inherit on Railway) so the feed and
    the scanner always agree on the location."""
    base = os.environ.get("ONUS4_MEMORY") or memory_db_path or "onus4_memory.sqlite"
    directory = os.path.dirname(os.path.abspath(base))
    return os.path.join(directory, TRIGGER_FILENAME)


def request_marketing_run(memory_db_path: str | None = None) -> bool:
    """Drop the on-demand marketing trigger (the feed side). Returns whether the
    file was written. Best-effort — a filesystem hiccup is swallowed."""
    try:
        with open(marketing_run_trigger_path(memory_db_path), "w") as fh:
            fh.write(str(time.time()))
        return True
    except OSError:
        return False


def consume_marketing_run(memory_db_path: str | None = None) -> bool:
    """Claim a pending on-demand trigger (the scanner side): returns True and
    deletes the file if one was waiting, else False. Idempotent — the file is
    removed so the run happens exactly once per request."""
    path = marketing_run_trigger_path(memory_db_path)
    if not os.path.exists(path):
        return False
    try:
        os.remove(path)
    except OSError:
        return False
    return True
