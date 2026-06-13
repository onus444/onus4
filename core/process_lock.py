"""Single-instance enforcement via a PID lockfile.

Prevents multiple onus4 processes from running simultaneously and corrupting
the SQLite databases or burning API budget unobserved.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

log = logging.getLogger(__name__)

LOCK_PATH = Path("onus4.pid")


def _pid_is_running(pid: int) -> bool:
    """Check whether a given PID is alive (cross-platform)."""
    if pid <= 0:
        return False
    try:
        if sys.platform == "win32":
            import ctypes
            kernel32 = ctypes.windll.kernel32
            SYNCHRONIZE = 0x00100000
            handle = kernel32.OpenProcess(SYNCHRONIZE, False, pid)
            if not handle:
                return False
            kernel32.CloseHandle(handle)
            return True
        else:
            os.kill(pid, 0)
            return True
    except (OSError, ProcessLookupError):
        return False


def acquire() -> None:
    """Acquire the lock or exit. Call once at startup, BEFORE building the
    orchestrator (so we never half-initialize)."""
    if LOCK_PATH.exists():
        try:
            existing_pid = int(LOCK_PATH.read_text().strip())
        except (ValueError, OSError):
            existing_pid = 0
        if _pid_is_running(existing_pid):
            print(f"\nERROR: onus4 is already running (pid {existing_pid}).")
            print(f"To stop it: Stop-Process -Id {existing_pid} -Force")
            print(f"Or remove the stale lock: Remove-Item {LOCK_PATH}\n")
            sys.exit(1)
        else:
            log.warning("stale lockfile (pid %s no longer alive) — clearing",
                        existing_pid)
            try:
                LOCK_PATH.unlink()
            except OSError:
                pass

    LOCK_PATH.write_text(str(os.getpid()))
    log.info("onus4 lock acquired (pid %s, %s)", os.getpid(), LOCK_PATH.resolve())


def release() -> None:
    """Release the lock. Safe to call multiple times."""
    try:
        if LOCK_PATH.exists():
            try:
                stamped = int(LOCK_PATH.read_text().strip())
            except (ValueError, OSError):
                stamped = -1
            if stamped == os.getpid():
                LOCK_PATH.unlink()
                log.info("onus4 lock released (pid %s)", os.getpid())
            else:
                log.warning("lockfile pid %s != our pid %s — not removing",
                            stamped, os.getpid())
    except OSError as e:
        log.warning("could not release lockfile: %s", e)
