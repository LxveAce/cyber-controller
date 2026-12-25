"""A lock on a file that separate processes share.

For a read, change and write of one small file that more than one process may make: the gate's
settings (the app and a gate command in a terminal) and the activity log (the same two, and a
second window). The lock is advisory, which is enough between copies of this app.
"""

from __future__ import annotations

import contextlib
import logging
import os
import time
from pathlib import Path

from src.security.win_acl import secure_dir

log = logging.getLogger(__name__)

#: How long :func:`required_lock` keeps trying, about as long as the system's own wait.
_REQUIRED_WAIT_SECS = 10.0
_RETRY_SECS = 0.1


class LockNotHeld(OSError):
    """The lock could not be taken within the wait. Its words name no file: they can reach a
    person who is not let in yet, and the path holds the account's name. The path and the
    system's cause are in :attr:`path` and :attr:`cause`, and in the log."""

    WORDS = "The file is in use by another program of this app. Try again in a moment."

    def __init__(self, path: Path, cause: OSError):
        super().__init__(self.WORDS)
        self.path, self.cause = path, cause


def _lock(fh, *, wait: bool) -> None:
    if os.name == "nt":
        import msvcrt
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(fh) -> None:
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except (OSError, ImportError):
        pass
    with contextlib.suppress(OSError):
        fh.close()


def _take(lock_path: Path):
    """The lock file, open and locked now, or OSError."""
    secure_dir(lock_path.parent)
    fh = open(lock_path, "a+b")
    try:
        _lock(fh, wait=False)
    except BaseException:
        fh.close()
        raise
    return fh


@contextlib.contextmanager
def required_lock(lock_path: Path):
    """Hold the lock file for the body, or raise :class:`LockNotHeld` with the cause.

    For a body that must not rewrite a file without the lock. A lock another process keeps, or
    a lock file that cannot be opened for a moment, is tried again until the wait is over.
    """
    deadline = time.monotonic() + _REQUIRED_WAIT_SECS
    while True:
        try:
            fh = _take(lock_path)
            break
        except OSError as exc:
            if time.monotonic() >= deadline:
                log.warning("%s could not be locked: %s", lock_path, exc)
                raise LockNotHeld(lock_path, exc) from exc
            time.sleep(_RETRY_SECS)
    try:
        yield
    finally:
        _unlock(fh)


@contextlib.contextmanager
def advisory_lock(lock_path: Path):
    """Hold the lock file for the body, and give whether it is held.

    Where the system has no such lock, the lock file cannot be made, or another process keeps
    the lock longer than the system waits, the body runs without it: the caller's lock inside
    its own process still holds, and a file that cannot be locked must not stop the app. What it
    gives is then False, for a body that must not rewrite a file without the lock; such a body
    takes :func:`required_lock` instead.
    """
    with contextlib.suppress(Exception):
        secure_dir(lock_path.parent)
    fh, held = None, False
    try:
        try:
            fh = open(lock_path, "a+b")
            _lock(fh, wait=True)
            held = True
        except (OSError, ImportError):
            pass
        yield held
    finally:
        if fh is not None:
            _unlock(fh)
