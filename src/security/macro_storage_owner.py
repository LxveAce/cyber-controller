"""One lock for everything that writes the vault and the secure container.

The gate commands can run in a terminal while the app is open, and both rewrite the same files:
the vault header, the vault data and the container entries. Each of those is a read, a change
and a replace, so two processes doing it at once can lose one of the two changes. Every such
writer takes :func:`storage_fence` first.

The lock belongs to one user account and one home folder. On Windows it is a named mutex. On
POSIX it is an advisory lock on the home folder itself. A second home folder (a portable copy,
a test run) has its own store and its own lock.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import threading
from pathlib import Path

from src.security.win_acl import _current_user_sid


class StorageUnavailable(RuntimeError):
    """The lock, or something the store needs, could not be established."""


class StorageBusy(StorageUnavailable):
    """Another operation holds the lock."""


_fence_thread = threading.local()


def _mutex_name(sid: str) -> str:
    home = os.path.normcase(str(Path.home().resolve()))
    store = hashlib.sha256(os.fsencode(home)).hexdigest()[:16]
    return f"Global\\CyberController.Storage.v1.{sid}.{store}"


@contextlib.contextmanager
def _windows_storage_fence(wait: bool):
    import ctypes
    from ctypes import wintypes

    sid = _current_user_sid()
    if not sid:
        raise StorageUnavailable("storage account unavailable")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.ReleaseMutex.argtypes = [wintypes.HANDLE]
    kernel.ReleaseMutex.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.CreateMutexW(None, False, _mutex_name(sid))
    if not handle:
        raise StorageUnavailable("storage owner unavailable")
    acquired = False
    try:
        status = kernel.WaitForSingleObject(handle, 0xFFFFFFFF if wait else 0)
        acquired = status in (0, 0x80)
        if status == 0x102:
            raise StorageBusy("storage owner busy")
        if status != 0:
            raise StorageUnavailable("storage owner could not be established")
        yield
    finally:
        if acquired:
            kernel.ReleaseMutex(handle)
        kernel.CloseHandle(handle)


@contextlib.contextmanager
def _posix_storage_fence(wait: bool):
    import fcntl

    home = Path.home().resolve(strict=True)
    fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    acquired = False
    try:
        info = os.fstat(fd)
        if (info.st_uid != os.geteuid() or info.st_mode & 0o022
                or not os.path.samestat(info, home.lstat())):
            raise StorageUnavailable("storage owner directory unavailable")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise StorageBusy("storage owner busy") from None
        acquired = True
        if not os.path.samestat(info, home.lstat()):
            raise StorageUnavailable("storage owner directory changed")
        yield
    finally:
        if acquired:
            with contextlib.suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
        with contextlib.suppress(OSError):
            os.close(fd)


@contextlib.contextmanager
def storage_fence(*, wait: bool = True):
    """Hold the store's lock for the body. The thread that holds it may take it again.

    With ``wait=False`` a lock held elsewhere raises :class:`StorageBusy` at once.
    """
    pid = os.getpid()
    owner = getattr(_fence_thread, "pid", None)
    if owner == pid:
        yield
        return
    if owner is not None or os.name not in ("nt", "posix"):
        raise StorageUnavailable("storage owner unavailable")
    native = _windows_storage_fence if os.name == "nt" else _posix_storage_fence
    with contextlib.ExitStack() as lease:
        try:
            lease.enter_context(native(wait))
        except (ImportError, OSError, AttributeError):
            raise StorageUnavailable("storage owner unavailable") from None
        _fence_thread.pid = pid
        try:
            yield
        finally:
            del _fence_thread.pid


def require_storage_owner() -> None:
    """Raise unless the calling thread holds the lock."""
    if getattr(_fence_thread, "pid", None) != os.getpid():
        raise StorageUnavailable("conditional storage owner unavailable")
