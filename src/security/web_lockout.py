"""The web login's own count of failed sign-ins.

It is kept in a file, so a program that restarts the server and goes on guessing gains nothing.
It is not the access gate's count. A web password guessed wrong from the network must not lock
the owner out of the unlock at the machine, and a wrong password at the machine is no guess at
the web login. The cooldown is the gate's: nothing after five failures in a row, then 30 seconds,
doubling to an hour.

The file sits beside the gate's settings. Whoever can write there can delete it, so nothing is
gained by treating a damaged file as anything but an empty one.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import tempfile
import threading
from pathlib import Path

from src.security import physical_key as pk
from src.security.encrypted_storage import parse_bounded_json
from src.security.win_acl import restrict_to_current_user, secure_dir

_NAME = "web_lockout.json"
_MAX_BYTES = 4096
_LOCK = threading.Lock()


def _path() -> Path:
    return pk._config_path().with_name(_NAME)


def _read() -> dict:
    """The count as ``{"failed_attempts", "last_failure_ts"}``. Zero when there is no file, or
    one that is not what this app writes."""
    empty = {"failed_attempts": 0, "last_failure_ts": 0}
    path = _path()
    try:
        if path.stat().st_size > _MAX_BYTES:
            return empty
        kept = parse_bounded_json(path.read_bytes())
    except (OSError, ValueError):
        return empty
    if type(kept) is not dict:
        return empty
    fails, stamp = kept.get("failed_attempts"), kept.get("last_failure_ts")
    if type(fails) is not int or not 0 <= fails <= pk._MAX_COUNTER:
        return empty
    if type(stamp) not in (int, float) or not math.isfinite(stamp) or stamp < 0:
        return empty
    return {"failed_attempts": fails, "last_failure_ts": stamp}


def _write(count: dict) -> None:
    path = _path()
    secure_dir(path.parent)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(json.dumps(count).encode("utf-8"))
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)
    restrict_to_current_user(path)


def status() -> dict:
    """``{"failed_attempts", "locked", "remaining_secs"}`` for the web login."""
    with _LOCK:
        count = _read()
        now = pk._now()
        if count["last_failure_ts"] > now:
            # The clock went back since the failure. The wait is one cooldown from now, and that
            # is written down, or it would start again at every look.
            count["last_failure_ts"] = now
            with contextlib.suppress(OSError):
                _write(count)
        remaining = pk._lockout_remaining(count)
    return {"failed_attempts": count["failed_attempts"], "locked": remaining > 0,
            "remaining_secs": remaining}


def record_failure() -> None:
    """A sign-in with a wrong name or password was made."""
    with _LOCK:
        count = _read()
        _write({"failed_attempts": min(count["failed_attempts"] + 1, pk._MAX_COUNTER),
                "last_failure_ts": pk._now()})


def record_success() -> None:
    """A sign-in succeeded: the count starts again."""
    with _LOCK:
        if _read()["failed_attempts"]:
            _write({"failed_attempts": 0, "last_failure_ts": 0})
