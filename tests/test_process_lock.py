"""PID lockfile single-instance enforcement.

The lock stops a second onus4 'run' from silently starting alongside a live
one (the failure that left two bots posting to Discord for hours). A stale
lock from a crashed process must clear itself; a live one must refuse the
second start.
"""

import os

import pytest

import core.process_lock as pl


@pytest.fixture
def lockfile(tmp_path, monkeypatch):
    """Point the lockfile at an isolated temp path so tests never touch the
    real onus4.pid in the repo root."""
    path = tmp_path / "onus4.pid"
    monkeypatch.setattr(pl, "LOCK_PATH", path)
    return path


def test_acquire_creates_lockfile_with_our_pid(lockfile):
    pl.acquire()
    assert lockfile.exists()
    assert int(lockfile.read_text().strip()) == os.getpid()


def test_release_removes_lockfile(lockfile):
    pl.acquire()
    assert lockfile.exists()
    pl.release()
    assert not lockfile.exists()


def test_release_is_idempotent(lockfile):
    pl.acquire()
    pl.release()
    pl.release()                # second call must be a no-op, not an error
    assert not lockfile.exists()


def test_release_leaves_foreign_lockfile_alone(lockfile):
    """A lockfile stamped with a different PID is not ours to remove."""
    lockfile.write_text(str(os.getpid() + 1))
    pl.release()
    assert lockfile.exists()


def test_stale_lockfile_is_cleared(lockfile, monkeypatch):
    """A lockfile whose PID is no longer alive is treated as stale and the new
    process takes the lock."""
    lockfile.write_text("999999")
    monkeypatch.setattr(pl, "_pid_is_running", lambda pid: False)
    pl.acquire()
    assert int(lockfile.read_text().strip()) == os.getpid()


def test_live_lock_refuses_second_acquire(lockfile, monkeypatch):
    """A lockfile whose PID is alive blocks a second acquire — it exits."""
    lockfile.write_text("12345")
    monkeypatch.setattr(pl, "_pid_is_running", lambda pid: True)
    with pytest.raises(SystemExit) as exc:
        pl.acquire()
    assert exc.value.code == 1
    # The existing lock is untouched: still the original PID.
    assert lockfile.read_text().strip() == "12345"


def test_corrupt_lockfile_treated_as_stale(lockfile):
    """A garbage lockfile (not an int) is parsed as PID 0, which is never a
    live process, so it's cleared and the bot can start."""
    lockfile.write_text("not-a-pid")
    pl.acquire()
    assert int(lockfile.read_text().strip()) == os.getpid()
