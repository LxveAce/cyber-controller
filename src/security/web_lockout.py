"""The web login's own count of failed sign-ins, kept per client address.

It is kept in a file, so a program that restarts the server and goes on guessing gains nothing.
It is not the access gate's count. A web password guessed wrong from the network must not lock
the owner out of the unlock at the machine, and a wrong password at the machine is no guess at
the web login. The cooldown is the gate's: nothing after five failures in a row, then 30 seconds,
doubling to an hour.

Each address has its own count, so a guesser locks out only itself and the owner signing in from
elsewhere is never refused for it. An IPv6 client is counted by its /64, the block one host is
usually given whole.

The table has a size. At most ``_MAX_CLIENTS`` addresses keep a count of their own, and every
other address shares one count, so a guesser holding any number of addresses is held to
``_MAX_CLIENTS + 1`` addresses' allowance. The last ``_MAX_KNOWN`` addresses that signed in are
always counted on their own, so a table filled by guessers never puts the owner in the shared
count. A count, the shared one too, is forgotten only once its last failure is ``_RETAIN_SECS``
old, whether or not it reached the lockout.
"""

from __future__ import annotations

import contextlib
import ipaddress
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
_MAX_CLIENTS = 256
_MAX_KNOWN = 16
# Forgetting sooner than this would pay a guesser for waiting. An address quiet below the
# lockout and then forgotten has had at most four guesses in a day; one that keeps guessing
# while locked gets about thirty-four, five, then one at the end of each cooldown up to the
# hour. Forgetting a count that reached the lockout is no gift either: it starts again at five.
# A full table of fresh counts sends new addresses to the shared count, never a known one.
_RETAIN_SECS = 24 * 3600
# The shared count of every address past the table. Not an address, so no client can be it.
_OTHERS = "others"
_MAX_BYTES = 128 * (_MAX_CLIENTS + _MAX_KNOWN + 1) + 64 * _MAX_KNOWN + 64
_LOCK = threading.Lock()
_EMPTY = {"failed_attempts": 0, "last_failure_ts": 0}


def _path() -> Path:
    return pk._config_path().with_name(_NAME)


def client_key(address: str) -> str:
    """The name *address* is counted under: an IPv4 address as it is, an IPv6 one by its /64,
    and anything that is not an address as itself."""
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return str(address)
    if parsed.version == 6:
        if parsed.ipv4_mapped is not None:
            return str(parsed.ipv4_mapped)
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
    """Every count kept by client key, and the addresses that signed in last, newest first.
    Both empty when there is no file, or one that is not what this app writes."""
    path = _path()
    try:
        if path.stat().st_size > _MAX_BYTES:
            return {}, []
        kept = parse_bounded_json(path.read_bytes())
    except (OSError, ValueError):
        return {}, []
    if type(kept) is not dict:
        return {}, []
    clients, known = kept.get("clients"), kept.get("known", [])
    if (type(clients) is not dict or len(clients) > _MAX_CLIENTS + _MAX_KNOWN + 1
            or type(known) is not list or len(known) > _MAX_KNOWN
            or not all(type(k) is str for k in known)):
        return {}, []
    table = {}
    for key, value in clients.items():
        count = _count(value)
        if type(key) is not str or count is None:
            return {}, []
        table[key] = count
    return table, known


def _write(table: dict[str, dict], known: list[str]) -> None:
    path = _path()
    secure_dir(path.parent)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(json.dumps({"clients": table, "known": known}).encode("utf-8"))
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


def _slot(table: dict[str, dict], known: list[str], key: str) -> str:
    """The key *key* is counted under: its own, or the shared one when the table is full.
    Counts past their keeping time are dropped from *table* first."""
    now = pk._now()
    for old in [k for k, c in table.items() if now - c["last_failure_ts"] > _RETAIN_SECS]:
        del table[old]
    if key in table or key in known:
        return key
    strangers = sum(1 for k in table if k != _OTHERS and k not in known)
    return key if strangers < _MAX_CLIENTS else _OTHERS


def status(address: str) -> dict:
    """``{"failed_attempts", "locked", "remaining_secs"}`` for sign-ins from *address*."""
    with _LOCK:
        table, known = _read()
        slot = _slot(table, known, client_key(address))
        count = table.get(slot, dict(_EMPTY))
        now = pk._now()
        if count["last_failure_ts"] > now:
            # The clock went back since the failure. The wait is one cooldown from now, and that
            # is written down, or it would start again at every look.
            count["last_failure_ts"] = now
            table[slot] = count
            with contextlib.suppress(OSError):
                _write(table, known)
        remaining = pk._lockout_remaining(count)
    return {"failed_attempts": count["failed_attempts"], "locked": remaining > 0,
            "remaining_secs": remaining}


def record_failure(address: str) -> None:
    """A sign-in from *address* with a wrong name or password was made."""
    with _LOCK:
        table, known = _read()
        slot = _slot(table, known, client_key(address))
        count = table.get(slot, _EMPTY)
        table[slot] = {"failed_attempts": min(count["failed_attempts"] + 1, pk._MAX_COUNTER),
                       "last_failure_ts": pk._now()}
        _write(table, known)


def record_success(address: str) -> None:
    """A sign-in from *address* succeeded: its count starts again, and it is known from now on.
    The shared count is left as it is: one address knowing the password says nothing of the
    others."""
    key = client_key(address)
    with _LOCK:
        table, known = _read()
        now_known = [key, *(k for k in known if k != key)][:_MAX_KNOWN]
        if table.pop(key, None) is not None or now_known != known:
            _write(table, now_known)
