"""A lock on a file that separate processes share.

For a read, change and write of one small file that more than one process may make: the gate's
settings (the app and a gate command in a terminal) and the activity log (the same two, and a
second window). The lock is advisory, which is enough between copies of this app.
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path

from src.security.win_acl import secure_dir


@contextlib.contextmanager
def advisory_lock(lock_path: Path):
    """Hold the lock file for the body, and give whether it is held.

    Where the system has no such lock, the lock file cannot be made, or another process keeps
    the lock longer than the system waits, the body runs without it: the caller's lock inside
    its own process still holds, and a file that cannot be locked must not stop the app. What it
    gives is then False, for a body that must not rewrite a file without the lock.
    """
    with contextlib.suppress(Exception):
        secure_dir(lock_path.parent)
    fh, held = None, False
    try:
        try:
            fh = open(lock_path, "a+b")
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            held = True
        except (OSError, ImportError):
            pass
        yield held
    finally:
        if fh is not None:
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
