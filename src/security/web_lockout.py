"""The web login's own count of failed sign-ins.

It is kept in a file, so a program that restarts the server and goes on guessing gains nothing.
It is not the access gate's count. A web password guessed wrong from the network must not lock
the owner out of the unlock at the machine, and a wrong password at the machine is no guess at
the web login. The cooldown is the gate's: nothing after five failures in a row, then 30 seconds,
doubling to an hour.

Every address that has not signed in before shares one count, so a guesser on any number of
addresses gets one allowance in all. The last ``_MAX_KNOWN`` addresses that signed in (an IPv6
one by its /64) and this computer each keep a count of their own, and are never refused for the
guesser. The owner at an address that never signed in is refused while the shared count is
locked: that is the price of a limit that does not depend on the address.

A sign-in takes its attempt before the password is checked, in one step with the cooldown test,
and a right password gives it back. Tested after the check, sign-ins sent together all passed.
"""

from __future__ import annotations

import contextlib
import errno
import ipaddress
import json
import logging
import math
import os
import tempfile
import threading
from pathlib import Path

from src.security import physical_key as pk
from src.security.encrypted_storage import parse_bounded_json
from src.security.file_lock import (
    NotRead,
    NotReplaced,
    is_in_use,
    read_when_free,
    replace_when_free,
)
from src.security.win_acl import owner_only, secure_dir

log = logging.getLogger(__name__)

_NAME = "web_lockout.json"
_MAX_KNOWN = 16
_OTHERS = "others"
# Behind a proxy on this computer that is not named as trusted, every client arrives from
# loopback and shares this count. That is how every client was counted before counts were kept
# apart, and it is still one count with the same cooldown, so the limit holds.
_HERE = "this computer"
# A shared count that never forgot would leave every new device one try an hour for good after
# a single attack, since no sign-in resets it. A day of quiet is longer than the longest cooldown,
# so a guesser who waits a day for five more tries gets fewer than one who keeps guessing.
_RETAIN_SECS = 24 * 3600
_MAX_BYTES = 128 * (_MAX_KNOWN + 2) + 64 * _MAX_KNOWN + 64
_LOCK = threading.Lock()
#: What a sign-in is told when take_attempt could not count it.
NOT_COUNTED = ("The sign-in count is in use by another program, so the password was not checked. "
               "Try again in a moment. If this goes on, the app's log names the file.")
_EMPTY = {"failed_attempts": 0, "last_failure_ts": 0}


def _path() -> Path:
    return pk._config_path().with_name(_NAME)


def _client(address: str) -> str:
    """*address* as it is remembered: this computer as one, an IPv6 address by its /64."""
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return str(address)
    if parsed.version == 6 and parsed.ipv4_mapped is not None:
        parsed = parsed.ipv4_mapped
    if parsed.is_loopback:
        return _HERE
    if parsed.version == 6:
        return str(ipaddress.ip_network(f"{parsed}/64", strict=False))
    return str(parsed)


def _count(kept: object) -> dict | None:
    if type(kept) is not dict:
        return None
    fails, stamp = kept.get("failed_attempts"), kept.get("last_failure_ts")
    if type(fails) is not int or not 0 <= fails <= pk._MAX_COUNTER:
        return None
    if type(stamp) not in (int, float) or not math.isfinite(stamp) or stamp < 0:
        return None
    return {"failed_attempts": fails, "last_failure_ts": stamp}


def _read() -> tuple[dict[str, dict], list[str]]:
    """The counts by slot and the addresses that signed in last, newest first. Both empty when
    there is no file, one that cannot be read, or one that is not what this app writes. NotRead
    when another program holds the file or the system is short of handles or memory: that passes,
    and an empty table written over the file would end a guesser's lock."""
    path = _path()
    try:
        if path.stat().st_size > _MAX_BYTES:
            return {}, []
        kept = parse_bounded_json(read_when_free(path))
    except (FileNotFoundError, ValueError):
        return {}, []
    except OSError as why:
        log.warning("The web sign-in count could not be read: %s", why)
        short = why.errno in (errno.EMFILE, errno.ENFILE, errno.ENOMEM)
        if not short and not is_in_use(path, why):
            # Closed to this account or failing on the disk: waiting cures neither, and whoever
            # closed it could have deleted it.
            return {}, []
        raise NotRead(path, why) from why
    if type(kept) is not dict:
        return {}, []
    counts, known = kept.get("counts"), kept.get("known", [])
    if (type(counts) is not dict or type(known) is not list or len(known) > _MAX_KNOWN
            or not all(type(k) is str for k in known)
            or not set(counts) <= {_OTHERS, _HERE, *known}):
        return {}, []
    table = {key: _count(value) for key, value in counts.items()}
    if None in table.values():
        return {}, []
    return table, known


def _write(table: dict[str, dict], known: list[str]) -> None:
    path = _path()
    secure_dir(path.parent)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(json.dumps({"counts": table, "known": known}).encode("utf-8"))
            out.flush()
            os.fsync(out.fileno())
        replace_when_free(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)
    owner_only(path)


def _slot(address: str, known: list[str]) -> str:
    client = _client(address)
    return client if client == _HERE or client in known else _OTHERS


def _current(table: dict[str, dict], slot: str) -> dict:
    count = dict(table.get(slot, _EMPTY))
    if pk._now() - count["last_failure_ts"] > _RETAIN_SECS:
        return dict(_EMPTY)
    return count


def _status(count: dict, slot: str) -> dict:
    remaining = pk._lockout_remaining(count)
    return {"failed_attempts": count["failed_attempts"], "locked": remaining > 0,
            "remaining_secs": remaining, "shared": slot == _OTHERS}


def status(address: str) -> dict:
    """``{"failed_attempts", "locked", "remaining_secs", "shared"}`` for sign-ins from
    *address*; ``shared`` is true for an address counted with every other new one. A count that
    cannot be read shows as none: no password is judged on this, :func:`take_attempt` refuses."""
    with _LOCK:
        try:
            table, known = _read()
        except NotRead:
            table, known = {}, []
        slot = _slot(address, known)
        count = _current(table, slot)
        if count["last_failure_ts"] > pk._now():
            # The clock went back since the failure. The wait is one cooldown from now, and that
            # is written down, or it would start again at every look.
            count["last_failure_ts"] = pk._now()
            table[slot] = count
            with contextlib.suppress(OSError):
                _write(table, known)
        return _status(count, slot)


def take_attempt(address: str) -> dict:
    """Count a sign-in from *address* before its password is checked, unless its count is
    locked. Returns the status the sign-in met: ``locked`` true when it is refused and nothing
    was counted, false when its attempt was counted. NotRead when the count could not be read for
    now, NotReplaced when it could not be written: the password is then not to be judged."""
    with _LOCK:
        table, known = _read()
        slot = _slot(address, known)
        count = _current(table, slot)
        met = _status(count, slot)
        if not met["locked"]:
            table[slot] = {"failed_attempts": min(count["failed_attempts"] + 1, pk._MAX_COUNTER),
                           "last_failure_ts": pk._now()}
            _write(table, known)
        return met


def record_success(address: str) -> None:
    """A sign-in from *address* had the right password. Its own count starts again, or the
    shared count gets back the one attempt it took, and the address is known from now on."""
    try:
        _give_back(address)
    except (NotRead, NotReplaced):
        # The password was right and stays right. The attempt it took is left standing.
        log.exception("the web sign-in count could not be reset after a sign-in")


def _give_back(address: str) -> None:
    with _LOCK:
        table, known = _read()
        before = (json.dumps(table, sort_keys=True), known)
        slot = _slot(address, known)
        if slot == _OTHERS:
            if slot in table:
                taken = table[slot]
                table[slot] = {**taken, "failed_attempts": max(taken["failed_attempts"] - 1, 0)}
        else:
            table.pop(slot, None)
        client = _client(address)
        if client != _HERE:
            known = [client, *(k for k in known if k != client)][:_MAX_KNOWN]
        table = {k: v for k, v in table.items() if k in (_OTHERS, _HERE, *known)}
        if (json.dumps(table, sort_keys=True), known) != before:
            _write(table, known)
