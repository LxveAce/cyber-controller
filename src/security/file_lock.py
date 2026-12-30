"""A lock on a file that separate processes share, and a short wait for one another program holds.

For a read, change and write of one small file that more than one process may make: the gate's
settings (the app and a gate command in a terminal) and the activity log (the same two, and a
second window). The lock is advisory, which is enough between copies of this app. It does not
keep a virus scanner or a backup tool away, and Windows refuses to replace a file such a program
has open, or to read one it holds: :func:`replace_when_free` and :func:`read_when_free` wait a
moment for it.
"""

from __future__ import annotations

import contextlib
import logging
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path

from src.security.win_acl import secure_dir

log = logging.getLogger(__name__)

#: How long :func:`required_lock` keeps trying, about as long as the system's own wait.
_REQUIRED_WAIT_SECS = 10.0
_RETRY_SECS = 0.1
#: Far under required_lock's ten seconds: a replace is tried again with that lock held.
_BUSY_WAIT_SECS = 0.5
_BUSY_RETRY_SECS = 0.05


class LockNotHeld(OSError):
    """The lock could not be taken within the wait. Its words name no file: they can reach a
    person who is not let in yet, and the path holds the account's name. The path and the
    system's cause are in :attr:`path` and :attr:`cause`, and in the log."""

    WORDS = "The file is in use by another program of this app. Try again in a moment."

    def __init__(self, path: Path, cause: OSError):
        super().__init__(self.WORDS)
        self.path, self.cause = path, cause


class NotReplaced(LockNotHeld):
    """A file could not be put in place within the wait. To a caller it is what LockNotHeld is:
    nothing was changed, and a second try may pass."""

    WORDS = "The file is in use by another program. Try again in a moment."


class NotRead(LockNotHeld):
    """A file that is there could not be read, so the change that needs what it holds was not
    made. Written from nothing, the file would lose all of it."""

    WORDS = NotReplaced.WORDS


def _refused_for_a_moment(exc: OSError) -> bool:
    """Whether Windows refused because another program has the file open: access denied, a
    sharing violation or a lock violation. Opening a file goes through the C library, which
    drops the Windows number and leaves a bare "permission denied". On any other system that
    is about the file's mode, and waiting does not change it."""
    if not isinstance(exc, PermissionError):
        return False
    number = getattr(exc, "winerror", None)
    return number in (5, 32, 33) or number is None and sys.platform == "win32"


def _when_free(step: Callable):
    """What *step* gives, tried again while Windows refuses it for a moment. The last refusal is
    raised when the wait is over; any other OSError at once."""
    deadline = time.monotonic() + _BUSY_WAIT_SECS
    while True:
        try:
            return step()
        except OSError as exc:
            if not _refused_for_a_moment(exc) or time.monotonic() >= deadline:
                raise
        time.sleep(_BUSY_RETRY_SECS)


def replace_when_free(origin: str | os.PathLike[str], target: Path) -> None:
    """os.replace, tried again while Windows refuses it for a moment. :class:`NotReplaced` when
    the wait is over, with the cause logged. Any other OSError at once."""
    try:
        _when_free(lambda: os.replace(origin, target))
    except OSError as exc:
        if not _refused_for_a_moment(exc):
            raise
        log.warning("%s could not be replaced: %s", target, exc)
        raise NotReplaced(target, exc) from exc


def read_when_free(path: Path) -> bytes:
    """path.read_bytes(), tried again the same way. The last refusal is raised when the wait is
    over; any other OSError at once."""
    return _when_free(path.read_bytes)


def is_in_use(path: Path, refusal: OSError, *, writing: bool = False) -> bool:
    """Whether another program's hold on *path*, and not a permission, gave the *refusal* to read
    it, or with *writing* to open it for both. A hold that ended since counts too: what the file
    holds is then still unread."""
    if sys.platform != "win32" or not _refused_for_a_moment(refusal):
        return False
    import _winapi
    share_all = 0x7
    # A file that may be read but not written opens for reading, and would pass for a held one.
    access = _winapi.GENERIC_READ | (_winapi.GENERIC_WRITE if writing else 0)
    try:
        # Only this call keeps the Windows number that tells a hold from a permission.
        handle = _winapi.CreateFile(str(path), access, share_all, 0,
                                    _winapi.OPEN_EXISTING, 0, 0)
    except OSError as exc:
        return exc.winerror in (32, 33)
    _winapi.CloseHandle(handle)
    return True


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


def _open_locked(lock_path: Path, *, wait: bool = False):
    fh = open(lock_path, "a+b")
    try:
        _lock(fh, wait=wait)
    except BaseException:
        fh.close()
        raise
    return fh


def _take(lock_path: Path, *, wait: bool = False):
    """The lock file, open and locked, in a folder made owner-only, or OSError.

    The folder is secured with the lock held. Windows opens every file in a folder to pass its
    new permissions on, and refuses to replace a file that is open: a process that secured the
    folder while it waited made the holder's write fail.
    """
    folder = lock_path.parent
    folder.mkdir(parents=True, exist_ok=True)
    try:
        fh = _open_locked(lock_path, wait=wait)
    except OSError as exc:
        if exc.filename is not None and not is_in_use(lock_path, exc, writing=True):
            # The folder's own permissions may be what refused. A lock file that is only in use
            # is left alone, as its holder may be writing.
            secure_dir(folder)
        raise
    try:
        secure_dir(folder)
    except BaseException:
        _unlock(fh)
        raise
    return fh


def hold(lock_path: Path):
    """The lock file, open and locked now, for an owner that keeps it longer than one body.

    Its folder is the caller's to make and protect, and is not made here: one that went away with
    its drive must not come back empty in the same place. OSError where another holder has the
    lock or it cannot be locked. Only a lock file that could not be opened gives the error a file
    name.
    """
    try:
        return _open_locked(lock_path)
    except ImportError as exc:
        raise OSError("this system has no file locks") from exc


def release(held) -> None:
    """Give back what :func:`hold` gave."""
    _unlock(held)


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
    fh = None
    with contextlib.suppress(Exception):
        fh = _take(lock_path, wait=True)
    try:
        yield fh is not None
    finally:
        if fh is not None:
            _unlock(fh)
