"""Physical-key access gate — unlock the app with an admin password and/or a provisioned USB key.

Owner-only, DEFENSIVE access control for a controller you own. The gate is FAIL-CLOSED: if a
policy is configured, the app does not start until it is satisfied (or the user cancels, which
exits). An unconfigured gate is a no-op (the app starts normally) — this is the safe default.

Design (honest threat model: this DETERS casual/opportunistic access; it is NOT proof against a
funded forensic adversary who can image the disk and the USB):

  * "Create physical key" generates a random 32-byte secret, writes it to a chosen USB volume as
    ``.cyber-controller-key.json``, and stores ONLY a scrypt VERIFIER (salted hash) of that secret
    in the app config. The secret itself never lives in the app config, so a copied app config
    cannot reconstruct the key, and the stored verifier cannot be replayed onto a USB without the
    original secret. (A determined attacker who copies the USB file can clone the key — documented.)
  * The admin password is likewise stored only as a salted scrypt verifier.
  * Policy: ``both`` (password AND key, default — highest assurance), ``either`` (password OR key),
    ``password`` (password only), ``key`` (key only).

All crypto is stdlib (``hashlib.scrypt`` + ``hmac.compare_digest``). The config is written
owner-only (NTFS ACL on Windows via win_acl; 0600 elsewhere). Secrets are never logged.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import logging
import math
import os
import re
import secrets
import stat
import string
import tempfile
import threading
from pathlib import Path
from typing import NamedTuple, Optional

from src.core.storage import paths
from src.security import audit_trail, recovery_code
from src.security.encrypted_storage import fixed_hex as _hex
from src.security.encrypted_storage import parse_bounded_json
from src.security.file_lock import (
    LockNotHeld,
    NotRead,
    is_in_use,
    read_when_free,
    replace_when_free,
    required_lock,
)
from src.security.win_acl import owner_only, secure_dir

log = logging.getLogger(__name__)

KEY_FILENAME = ".cyber-controller-key.json"
#: The name a new key is written under until it takes the key file's place.
STAGED_KEY_FILENAME = KEY_FILENAME + ".new"
_KEY_NOTE = "Cyber Controller physical key — keep this USB safe; do not share."

# scrypt work factors (interactive-unlock grade; matches encrypted_storage).
_N, _R, _P, _DKLEN = 2 ** 15, 8, 1, 32
_MAXMEM = 128 * 1024 * 1024  # headroom so N=2**15 doesn't trip OpenSSL's default maxmem cap

POLICIES = ("both", "either", "password", "key")
DEFAULT_POLICY = "both"

# What a gate file and a key file may hold. Every released writer produced exactly these shapes,
# and a file of any other shape is not one this app wrote: it is corrupt, and the gate stays
# closed. Nothing is coerced. True is not 1 and "8" is not 8.
_SALT_BYTES, _HASH_BYTES, _SECRET_BYTES = 16, 32, 32
_MAX_CONFIG_BYTES = 64 * 1024
_MAX_KEY_FILE_BYTES = 4096
_MAX_COUNTER = 1_000_000
_MAX_WIPE_THRESHOLD = 100
#: One slip at the prompt, or two, must not destroy everything.
_MIN_WIPE_THRESHOLD = 3
_MAX_PASSWORD_CHARS = 1024
_KEY_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")
_COUNTERS = ("failed_attempts", "wipe_failures", "wipe_on_failures")
_OPEN_BYTES = 32


def _config_path() -> Path:
    return paths.file("gate")


def _scrypt(data: bytes, salt: bytes) -> bytes:
    return hashlib.scrypt(data, salt=salt, n=_N, r=_R, p=_P, dklen=_DKLEN, maxmem=_MAXMEM)


def _make_verifier(data: bytes) -> dict:
    salt = os.urandom(16)
    return {"salt": salt.hex(), "hash": _scrypt(data, salt).hex(), "n": _N, "r": _R, "p": _P}


def _check_verifier(data: bytes, ver) -> bool:
    """True when *data* is what *ver* was made from. False for anything that is not a verifier
    this app wrote, and for data that is not bytes."""
    salt = _hex(ver.get("salt"), _SALT_BYTES) if type(ver) is dict else None
    want = _hex(ver.get("hash"), _HASH_BYTES) if type(ver) is dict else None
    if salt is None or want is None or type(data) is not bytes:
        return False
    if any(name in ver and not _is_int(ver[name], fixed, fixed)
           for name, fixed in (("n", _N), ("r", _R), ("p", _P))):
        return False
    return hmac.compare_digest(_scrypt(data, salt), want)


def _is_int(value, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


def _admit_verifier(ver, *, key: bool) -> dict:
    """*ver* if it is a verifier as this app writes one. A key's verifier carries its key id.

    Raises:
        ValueError: it is not.
    """
    if type(ver) is not dict:
        raise ValueError("a verifier is not an object")
    allowed = {"salt", "hash", "n", "r", "p"} | ({"key_id"} if key else set())
    if set(ver) - allowed:
        raise ValueError("a verifier has a field this app does not write")
    if _hex(ver.get("salt"), _SALT_BYTES) is None or _hex(ver.get("hash"), _HASH_BYTES) is None:
        raise ValueError("a verifier's salt or hash is not what this app writes")
    for name, fixed in (("n", _N), ("r", _R), ("p", _P)):
        if name in ver and not _is_int(ver[name], fixed, fixed):
            raise ValueError("a verifier's cost is not the one this app uses")
    if key and not (type(ver.get("key_id")) is str and _KEY_ID.fullmatch(ver["key_id"])):
        raise ValueError("a key's verifier has no usable key id")
    return ver


def _admit_config(raw) -> dict:
    """*raw* with the defaults filled in, if it is a gate file as this app writes one.

    A field this version does not know is kept as it is: a newer version may have written it,
    and dropping it on the next write would damage that version's gate.

    Raises:
        ValueError: it is not.
    """
    if type(raw) is not dict or "__corrupt__" in raw:
        raise ValueError("the gate file is not an object")
    cfg = dict(raw)
    if "version" in cfg and not _is_int(cfg["version"], 1, 1):
        raise ValueError("the gate file is of a version this app does not read")
    if "wiped" in cfg:
        # What a duress wipe puts in the gate file's place. It is the whole file: a mark beside
        # a factor would be a gate that asks for a secret this copy has destroyed.
        mark = cfg["wiped"]
        if (type(mark) is not dict or set(mark) != {"at", "after_failures"}
                or type(mark["at"]) not in (int, float) or not math.isfinite(mark["at"])
                or mark["at"] < 0 or not _is_int(mark["after_failures"], 0, _MAX_COUNTER)):
            raise ValueError("the mark of a wipe is not what this app writes")
        if set(cfg) - {"version", "wiped"}:
            raise ValueError("a wiped copy's gate file holds the mark of the wipe and nothing else")
        return {**_defaults(), **cfg}
    cfg.setdefault("policy", DEFAULT_POLICY)
    if type(cfg["policy"]) is not str or cfg["policy"] not in POLICIES:
        raise ValueError("the gate file names no policy this app has")
    for name, is_key in (("password", False), ("key", True)):
        cfg.setdefault(name, None)
        if cfg[name] is not None:
            _admit_verifier(cfg[name], key=is_key)
    if "key_next" in cfg:
        _admit_verifier(cfg["key_next"], key=True)
    for name in ("recovery", "recovery_next"):
        if name in cfg:
            _admit_verifier(cfg[name], key=False)
    if "open" in cfg:
        if _hex(cfg["open"], _OPEN_BYTES) is None:
            raise ValueError("the secret that keeps the vault open is not what this app writes")
        if cfg["password"] is not None or cfg["key"] is not None:
            raise ValueError("a gate that asks for a factor holds no way round it")
    for name in _COUNTERS:
        if name in cfg and not _is_int(cfg[name], 0, _MAX_COUNTER):
            raise ValueError(f"{name} is not a count")
    if cfg.get("wipe_on_failures", 0) > _MAX_WIPE_THRESHOLD:
        raise ValueError("the wipe threshold is beyond its limit")
    stamp = cfg.get("last_failure_ts", 0)
    if type(stamp) not in (int, float) or not math.isfinite(stamp) or stamp < 0:
        raise ValueError("the time of the last failure is not a time")
    return cfg


_SAID_CORRUPT: set[tuple[str, str]] = set()


def _defaults() -> dict:
    return {"version": 1, "policy": DEFAULT_POLICY, "password": None, "key": None}


def _read_config(*, to_change: bool = False) -> tuple[str, dict]:
    """The gate file as ``(state, config)``. The state is ``absent``, ``ok`` or ``corrupt``.

    A corrupt file gives the defaults with the ``__corrupt__`` mark, which every caller reads as
    a gate that is configured and cannot be passed.

    With *to_change* a file that is there and could not be read at all raises NotRead: nobody
    has seen that it is damaged, and the defaults written over it would drop the factors.
    """
    path = _config_path()
    try:
        if not path.exists():
            return "absent", _defaults()
        if path.stat().st_size > _MAX_CONFIG_BYTES:
            raise ValueError("the gate file is too large to be one")
        return "ok", _admit_config(parse_bounded_json(read_when_free(path)))
    except (OSError, ValueError) as why:
        if to_change and isinstance(why, OSError):
            log.warning("The access gate's settings could not be read, so they are not "
                        "changed: %s", why)
            raise NotRead(path, why) from why
        # Not the unconfigured default: that would turn a gate the owner set into no gate.
        if (str(path), str(why)) not in _SAID_CORRUPT:
            # Once for each reason: the file is read many times a minute while the app runs.
            _SAID_CORRUPT.add((str(path), str(why)))
            log.warning("Access-gate config present but not readable as one (%s): failing "
                        "closed", why)
        return "corrupt", {**_defaults(), "__corrupt__": True}


def load_config() -> dict:
    """The gate's configuration. A file that is there and is not a gate file gives the defaults
    with ``__corrupt__`` set: the gate is then closed, never open."""
    return _read_config()[1]


def config_state() -> str:
    """``absent`` (no file), ``unconfigured`` (a file, no factor), ``configured``, ``corrupt``,
    or ``wiped`` for a copy whose duress wipe ran."""
    state, cfg = _read_config()
    if state != "ok":
        return state
    if cfg.get("wiped"):
        return "wiped"
    return "configured" if cfg.get("password") or cfg.get("key") else "unconfigured"


def wiped() -> Optional[dict]:
    """The mark a duress wipe left in the gate file's place: ``at``, the time, and
    ``after_failures``. None for a copy that was not wiped."""
    return load_config().get("wiped")


def save_config(cfg: dict) -> None:
    # Never persist the transient corrupt sentinel into a fresh, valid file.
    cfg = {k: v for k, v in cfg.items() if k != "__corrupt__"}
    if cfg.get("password") or cfg.get("key"):
        # A gate that asks for something keeps no way round itself. Every writer of a factor
        # comes through here, so the secret that kept the vault open goes in that same write.
        cfg.pop("open", None)
    _admit_config(cfg)  # before any file is made: what is written must be readable again
    path = _config_path()
    secure_dir(path.parent)
    # access_gate.json is the single copy of the password/key verifiers, policy, and lockout counters,
    # and this is the HOT failed-attempt path (every wrong local/web unlock rewrites it). A plain
    # O_TRUNC rewrite interrupted by power loss / an OS kill leaves it 0-length/partial; load_config
    # then flags it corrupt and the gate fails CLOSED, bricking the owner out with only manual recovery.
    # Write atomically (temp + fsync + os.replace) so a torn write can't happen — mirrors settings.py.
    data = json.dumps(cfg, indent=2).encode("utf-8")
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        replace_when_free(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    owner_only(path)


# The failure counter is the backbone of the brute-force lockout, so incrementing it must be
# atomic. A bare load_config()→mutate→save_config() is a lost-update race: two concurrent unlock
# attempts (threads OR separate "relaunch and keep guessing" processes) both read N and both write
# N+1, so an increment vanishes and the counter never reaches the lockout threshold. _STATE_LOCK
# serializes threads in this process; _config_file_lock() serializes separate processes.
_STATE_LOCK = threading.Lock()


def _config_file_lock():
    """The lock on the gate's settings that separate processes share. Only ever entered by one
    thread at a time (under _STATE_LOCK), so there is no re-lock inside a process. A change that
    cannot take it raises LockNotHeld and is not made: without it, a gate command in a terminal
    and the app could each write over the other's change."""
    return required_lock(_config_path().with_suffix(".lock"))


def _locked_config_update(mutate, *, skip_if_corrupt: bool = False, over_unread: bool = False):
    """Atomically load→mutate→save the gate config under both locks. `mutate(cfg)` edits cfg in
    place; if it returns False the write is skipped (nothing changed). Returns mutate's value.

    *skip_if_corrupt* is set by the attempt-COUNTER writers (record_failed_attempt / record_successful_
    unlock). When the on-disk config is present but unreadable — the ``__corrupt__`` fail-closed
    sentinel — those writers must NOT rewrite it: save_config() strips ``__corrupt__``, so a counter
    write would launder the corrupt file into a clean NO-FACTOR default and silently destroy the
    fail-closed state (a configured gate becomes a no-op, or a vault-present gate becomes a permanent
    data-loss lockout). record_failed_attempt is reachable PRE-AUTH from the web remote on any wrong
    credential, so it must be inert on a corrupt config. Authoritative reconfigure writers (set
    password/key/policy) leave this False so the OWNER can still recover by overwriting a corrupt
    config. Returns None when the update is skipped for a corrupt config.

    That recovery is for content that was read and rejected. A file that could not be read raises
    NotRead and is left as it is, unless *over_unread* is set. That is for a writer that replaces
    all the file holds: the mark of a wipe, and a gate a person clears, for whom a file that no
    longer opens is the reason to ask."""
    with _STATE_LOCK:
        with _config_file_lock():
            cfg = _read_config(to_change=not over_unread)[1]
            if skip_if_corrupt and (cfg.get("__corrupt__") or cfg.get("wiped")):
                return None
            result = mutate(cfg)
            if result is not False:
                save_config(cfg)
    return result


def _now() -> float:
    import time
    return time.time()


# Brute-force lockout + duress wipe. A persistent failure counter (in the gate config, surviving a
# restart) defeats a "relaunch and keep guessing" brute force; after _LOCKOUT_AFTER consecutive
# failures an exponential, capped cooldown applies. If the owner OPTS IN (wipe_on_failures > 0),
# reaching that threshold triggers an anti-forensic wipe of the app's own secrets. Recorded centrally
# in check_access() so every unlock path (console / Qt / web) is covered.
_LOCKOUT_AFTER = 5
_LOCKOUT_BASE_SECS = 30
_LOCKOUT_MAX_SECS = 3600


# 30 s doubled seven times is past the one-hour cap, so no larger power is ever computed.
_MAX_DOUBLINGS = 7


def _lockout_remaining(cfg: dict) -> int:
    """Seconds left in the current cooldown (0 = not locked). Exponential after _LOCKOUT_AFTER.

    A stored time that is in the future means the clock went back since the failure. The wait
    is then one cooldown from now, never the years it would take the clock to catch up.
    """
    fails = int(cfg.get("failed_attempts", 0) or 0)
    if fails < _LOCKOUT_AFTER:
        return 0
    doublings = min(fails - _LOCKOUT_AFTER, _MAX_DOUBLINGS)
    cooldown = min(_LOCKOUT_BASE_SECS * (2 ** doublings), _LOCKOUT_MAX_SECS)
    now = _now()
    last = min(float(cfg.get("last_failure_ts", 0) or 0), now)
    return max(0, int(last + cooldown - now))


def _restart_a_lockout_from_the_future() -> None:
    """If the last failure is dated after now, date it now, and write that down.

    The clock went back: a flat battery, a board with no clock that started offline, a
    correction. Left alone, the cooldown would start again on every look and never end.
    """
    now = _now()

    def restart(cfg):
        if float(cfg.get("last_failure_ts", 0) or 0) <= now:
            return False
        cfg["last_failure_ts"] = now
    if float(load_config().get("last_failure_ts", 0) or 0) > now:
        _locked_config_update(restart, skip_if_corrupt=True)


def lockout_status() -> dict:
    _restart_a_lockout_from_the_future()
    cfg = load_config()
    rem = _lockout_remaining(cfg)
    return {"failed_attempts": int(cfg.get("failed_attempts", 0) or 0),
            "locked": rem > 0, "remaining_secs": rem}


def record_successful_unlock() -> None:
    """Reset the persistent failure counter after a successful unlock (atomically)."""
    def _reset(cfg):
        if not (cfg.get("failed_attempts") or cfg.get("last_failure_ts") or cfg.get("wipe_failures")):
            return False  # nothing to reset — skip the write
        cfg["failed_attempts"] = 0
        cfg["last_failure_ts"] = 0
        cfg["wipe_failures"] = 0  # a successful unlock disarms the wipe counter too
    _locked_config_update(_reset, skip_if_corrupt=True)


def record_failed_attempt(*, allow_wipe: bool = True) -> dict:
    """Increment the persistent counter, persist it, and fire the opt-in duress wipe if the
    configured threshold is reached. Returns the new lockout status (+ 'wipe_triggered').

    The increment is done under _locked_config_update so concurrent attempts can't lose it.

    *allow_wipe* gates the destructive duress wipe. It defaults True for the LOCAL console/Qt unlock
    surfaces. The network-facing web remote passes allow_wipe=False: the duress wipe is a PHYSICAL
    anti-forensic control (seizure), and a remote/pre-auth network actor must never be able to drive an
    irreversible wipe of the vault + gate config.

    The wipe is armed by a SEPARATE 'wipe_failures' counter that only local (allow_wipe) failures advance —
    the shared 'failed_attempts' lockout counter stays shared across all surfaces, but a network
    actor must not be able to pre-load the wipe counter so a later local slip trips it early."""
    _locked_config_update(_count_attempt, skip_if_corrupt=True)
    return _record_wrong_answer(allow_wipe=allow_wipe)


def _count_attempt(cfg: dict) -> None:
    cfg["failed_attempts"] = min(int(cfg.get("failed_attempts", 0) or 0) + 1, _MAX_COUNTER)
    cfg["last_failure_ts"] = _now()


def _record_wrong_answer(*, allow_wipe: bool) -> dict:
    """The outcome of a wrong answer whose attempt is already counted: the wipe counter moves
    on for a local failure, and the duress wipe runs at its threshold. Returns the lockout
    status (+ 'wipe_triggered')."""
    def _inc(cfg):
        if not allow_wipe:  # only LOCAL failures may arm the physical duress wipe
            return False
        cfg["wipe_failures"] = min(int(cfg.get("wipe_failures", 0) or 0) + 1, _MAX_COUNTER)
        return wipe_threshold(cfg), int(cfg.get("wipe_failures", 0) or 0)
    res = _locked_config_update(_inc, skip_if_corrupt=True)
    wiped = False
    # res is None when the config is present-but-corrupt: the counter is deliberately NOT written (the
    # gate stays fail-closed via config_is_corrupt), so there is no increment to evaluate for a wipe.
    if res:
        wipe_at, wipe_fails = res
        if allow_wipe and wipe_at > 0 and wipe_fails >= wipe_at:  # duress wipe outside the lock (may be slow)
            wiped = trigger_duress_wipe()
    st = lockout_status()
    st["wipe_triggered"] = wiped
    return st


def wipe_threshold(cfg: Optional[dict] = None) -> int:
    """After how many wrong secrets in a row the duress wipe runs. 0 is off. A number below
    the floor, which an older version could store, is read as the floor."""
    stored = int((load_config() if cfg is None else cfg).get("wipe_on_failures", 0) or 0)
    return max(stored, _MIN_WIPE_THRESHOLD) if stored else 0


def check_wipe_threshold(threshold: int) -> None:
    """Raise ValueError when *threshold* is not a number the duress wipe takes. Reads no gate."""
    if not _is_int(threshold, 0, _MAX_WIPE_THRESHOLD):
        raise ValueError(f"the wipe threshold is a whole number from 0 to {_MAX_WIPE_THRESHOLD}")
    if 0 < threshold < _MIN_WIPE_THRESHOLD:
        raise ValueError(f"the wipe threshold is 0 for off, or {_MIN_WIPE_THRESHOLD} or more: one "
                         "slip at the prompt, or two, must not destroy everything")


def set_wipe_on_failures(threshold: int) -> None:
    """OPT-IN duress self-wipe: after *threshold* wrong secrets in a row, the app's secrets are
    wiped. 0 disables (default). Owner-set knowingly; keep it well above _LOCKOUT_AFTER."""
    check_wipe_threshold(threshold)

    def _set(cfg):
        cfg["wipe_on_failures"] = threshold
    _locked_config_update(_set)


def _is_link(info: os.stat_result) -> bool:
    """A symbolic link, a junction or any other reparse point."""
    return (stat.S_ISLNK(info.st_mode)
            or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))


def _secure_delete(path: Path) -> bool:
    """Best-effort secure delete: overwrite content then unlink. Returns True ONLY when the file is
    verifiably gone afterwards — an anti-forensic control must never report a wipe it did not perform,
    so a swallowed PermissionError (file held open / read-only) must surface as a False result to the
    caller. (Honest caveat: on SSDs with wear-levelling/TRIM, overwrite is not a forensic guarantee —
    it destroys the live copy.)

    Only a plain file with one name is touched. A link, a junction, a folder, or a file that has a
    second hard link is left as it is and reported as not deleted: an overwrite through any of
    those destroys content that lives somewhere else. The file that was looked at is compared
    with the file that was opened, so a name swapped in between is not written to either."""
    path = Path(path)
    try:
        seen = os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    if _is_link(seen) or not stat.S_ISREG(seen.st_mode) or seen.st_nlink > 1:
        log.error("secure delete: %s is not a plain file with a single name, left untouched", path)
        return False
    try:
        fd = os.open(path, os.O_RDWR | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0))
        try:
            opened = os.fstat(fd)
            if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                    or not os.path.samestat(seen, opened)):
                log.error("secure delete: %s changed while it was being opened, left untouched",
                          path)
                return False
            n = max(opened.st_size, 1)
            for _ in range(2):
                os.lseek(fd, 0, os.SEEK_SET)
                junk = os.urandom(n)
                while junk:
                    junk = junk[os.write(fd, junk):]
                os.fsync(fd)
        finally:
            os.close(fd)
        os.remove(path)
    except FileNotFoundError:
        pass
    except Exception:
        try:
            path.unlink()
        except OSError:
            pass
    return not os.path.lexists(path)


def _files_under(top: Path):
    """Every file under *top*, without passing through a link or a junction.

    The duress wipe overwrites what this yields. Followed, a link placed inside the container
    would lead it to files that belong to something else."""
    try:
        if _is_link(os.lstat(top)):
            return
    except FileNotFoundError:
        return
    except OSError:
        yield top
        return
    pending = [Path(top)]
    while pending:
        folder = pending.pop()
        try:
            with os.scandir(folder) as entries:
                found = list(entries)
        except OSError:
            yield folder
            continue
        for entry in found:
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                yield Path(entry.path)
                continue
            if _is_link(info):
                continue
            if stat.S_ISDIR(info.st_mode):
                pending.append(Path(entry.path))
            else:
                yield Path(entry.path)


def trigger_duress_wipe() -> bool:
    """Anti-forensic wipe of the app's OWN secrets (gate config + encrypted vault) on a duress
    failed-attempt threshold. Best-effort secure overwrite+delete; NEVER touches anything outside the
    app's own data. Returns True ONLY when every targeted secret is verifiably gone afterwards — a wipe
    that could not destroy a file (held open, read-only, ACL) must NOT be reported as success, or the
    owner is falsely told their secrets were destroyed while recoverable ciphertext remains on disk.
    Defeats casual/seizure access to the secrets, NOT a forensic adversary on modern SSDs."""
    from src.security import access_gate, duress_wipe
    from src.security.macro_storage_owner import StorageUnavailable, storage_fence

    # Under the store's lock no other process is in the middle of writing these files, and the
    # open vault is dropped first so nothing here writes them back afterwards.
    try:
        with storage_fence():
            access_gate.revoke_current_vault()
            return duress_wipe.run()
    except StorageUnavailable:
        log.error("duress wipe: the storage lock could not be taken, so nothing was destroyed")
        return False


#: The second name the old settings are given, so that they can be overwritten once the mark of
#: the wipe has taken their place.
SECOND_NAME = ".wiping"


def mark_wiped() -> Optional[Path]:
    """Put the mark of a wipe in the gate file's place, in one step. From that step on the app
    stays shut, whatever happens to the rest of the wipe.

    Returns the second name of the old settings, which the caller overwrites and deletes. None
    when no second name could be made (a file system with no hard links): the old settings
    are then replaced and not overwritten.
    """
    path = _config_path()
    second = path.with_name(path.name + SECOND_NAME)
    named: list[Path] = []

    def mark(cfg):
        after = int(cfg.get("wipe_failures", 0) or 0)
        try:
            os.link(path, second)
            named.append(second)
        except FileExistsError:
            named.append(second)    # left by a wipe that was cut short, and still to be overwritten
        except OSError:
            log.error("duress wipe: the old gate settings could not be given a second name, so "
                      "they are replaced and not overwritten")
        cfg.clear()
        cfg.update({"version": 1, "wiped": {"at": _now(), "after_failures": after}})
    _locked_config_update(mark, over_unread=True)
    return named[0] if named else None


def clear_wiped() -> None:
    """Take the mark of a wipe away. The copy then has no gate file and starts fresh."""
    with _STATE_LOCK, _config_file_lock():
        if load_config().get("wiped"):
            _config_path().unlink(missing_ok=True)


def is_configured() -> bool:
    cfg = load_config()
    return bool(cfg.get("password") or cfg.get("key"))


def open_secret() -> Optional[bytes]:
    """What the app opens the vault with by itself, for a gate that was removed while its vault
    was kept. None for a gate that asks for a factor, and for one with no vault to keep."""
    cfg = load_config()
    return _hex(cfg["open"], _OPEN_BYTES) if "open" in cfg else None


def open_secret_in_a_damaged_file() -> Optional[bytes]:
    """The secret that kept the vault open, read out of a gate file that is no longer one this
    app admits, when it is still there to be read. For recovery: the vault says whether it is
    the right one."""
    path = _config_path()
    try:
        if path.stat().st_size > _MAX_CONFIG_BYTES:
            return None
        damaged = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return None
    return _hex(damaged.get("open"), _OPEN_BYTES) if type(damaged) is dict else None


def remove_factors(opening: Optional[bytes] = None) -> None:
    """The gate asks for nothing from now on, in one write: no password, no key, no recovery
    code, no duress threshold, no count of failures, and the default policy.

    The threshold goes with the factors. A gate set up again later is set up without being
    asked for anything, and it must not inherit a wipe its owner never armed on it.

    *opening* is the secret of a vault slot. It is kept in the gate file, and the app opens the
    vault with it by itself. What a version later than this one wrote into the file stays.
    """
    own = {"version", "policy", "password", "key", "key_next", "recovery", "recovery_next",
           "open", "last_failure_ts", "__corrupt__", *_COUNTERS}

    def remove(cfg):
        later = {name: value for name, value in cfg.items() if name not in own}
        cfg.clear()
        cfg.update(_defaults(), **later)
        if opening is not None:
            cfg["open"] = opening.hex()
    _locked_config_update(remove, over_unread=True)


def config_is_corrupt() -> bool:
    """True if a gate config file exists but couldn't be parsed. Callers must fail CLOSED: a
    configured gate that becomes unreadable must never silently degrade to the no-gate no-op."""
    return bool(load_config().get("__corrupt__"))


def config_held() -> bool:
    """For a gate file that was just found unreadable: whether another program's hold was the
    cause, and not damage or a permission.

    A gate that cannot be read is cleared without its password. A held file is no such gate: it
    can be let go before the write, and hold a password or the mark of a wipe."""
    try:
        return _read_config(to_change=True)[0] != "corrupt"
    except NotRead as refused:
        return is_in_use(refused.path, refused.cause)


def get_policy() -> str:
    return load_config().get("policy", DEFAULT_POLICY)


def check_policy_name(policy) -> None:
    """Raise ValueError when *policy* is not one of ``POLICIES``. Reads no gate."""
    if policy not in POLICIES:
        raise ValueError(f"policy must be one of {POLICIES}")


def check_policy(policy: str, cfg: dict) -> None:
    """Raise ValueError when *policy* is not one the gate in *cfg* can take."""
    check_policy_name(policy)
    # Refuse an exclusive policy whose required factor is not configured — otherwise
    # _evaluate_policy can never grant, and because every gate mutation runs enforce() first, the
    # owner is locked out of the app AND of correcting the policy in-app (recovery = deleting the
    # gate config + vault = data loss). 'both'/'either' stay allowed: _evaluate_policy only requires
    # factors that exist.
    if policy == "key" and not cfg.get("key"):
        raise ValueError(
            "cannot set policy 'key': no physical key is configured — create one first"
        )
    if policy == "password" and not cfg.get("password"):
        raise ValueError("cannot set policy 'password': no admin password is set — set one first")


def set_policy(policy: str) -> None:
    # Route through _locked_config_update (both locks) so this whole-config rewrite can't clobber a
    # concurrent lockout-counter increment with a stale snapshot (SEC lost-update) — see the note at
    # _locked_config_update. The factor-existence checks run inside the lock against the FRESH config.
    def _set(cfg):
        check_policy(policy, cfg)
        cfg["policy"] = policy
    _locked_config_update(_set)


def password_bytes(password) -> bytes:
    """*password* as the bytes its verifier and its vault slot are made from.

    Raises:
        ValueError: it is not text, is empty, is longer than any password, or holds a character
            that cannot be stored.
    """
    if type(password) is not str or not password:
        raise ValueError("password must not be empty")
    if len(password) > _MAX_PASSWORD_CHARS:
        raise ValueError(f"password is longer than {_MAX_PASSWORD_CHARS} characters")
    try:
        return password.encode("utf-8")
    except UnicodeEncodeError as bad:
        raise ValueError("password holds a character that cannot be stored") from bad


def set_admin_password(password: str, policy: Optional[str] = None) -> None:
    """Set the admin password, and with *policy* the policy too, in the same write."""
    # Compute the (slow) scrypt verifier BEFORE taking the lock, then apply it under
    # _locked_config_update so this whole-config rewrite can't roll back a concurrent lockout-counter
    # increment with a stale snapshot (SEC lost-update).
    ver = _make_verifier(password_bytes(password))

    def _set(cfg):
        cfg["password"] = ver
        if policy is not None:
            check_policy(policy, cfg)
            cfg["policy"] = policy
    _locked_config_update(_set)


def has_admin_password() -> bool:
    return load_config().get("password") is not None


def verify_admin_password(password: str) -> bool:
    ver = load_config().get("password")
    try:
        return bool(ver) and _check_verifier(password_bytes(password), ver)
    except ValueError:
        return False


def _new_key_id() -> str:
    alphabet = string.ascii_uppercase + string.digits
    return "CCK-" + "".join(secrets.choice(alphabet) for _ in range(8))


def new_key() -> tuple[str, bytes]:
    """A fresh key id and secret. Nothing is written."""
    return _new_key_id(), secrets.token_bytes(32)


def _key_verifier(kid: str, secret: bytes) -> dict:
    ver = _make_verifier(secret)
    ver["key_id"] = kid
    return ver


# A key is replaced in steps, so that the stick, the gate and the vault never disagree in a way
# that locks the owner out (src/security/gate_admin.py has the whole sequence). The new key is
# written beside the key file under a second name, the gate takes a second verifier for it, and
# only then does one rename put it in the key file's place. Until the change is finished the gate
# accepts either key, read from either file.

def stage_key_file(usb_dir: str | Path, kid: str, secret: bytes) -> Path:
    """Write a new key beside the key file, under its staging name, and read it back.

    The key file itself is not touched. A staging file left by an attempt that was cut short is
    replaced.
    """
    staged = Path(usb_dir) / STAGED_KEY_FILENAME
    with contextlib.suppress(FileNotFoundError):
        staged.unlink()
    payload = {"version": 1, "key_id": kid, "secret": secret.hex(), "note": _KEY_NOTE}
    fd = os.open(str(staged), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    with contextlib.suppress(OSError):
        os.chmod(staged, 0o600)
    if _read_key_secret(staged) != secret:
        with contextlib.suppress(OSError):
            staged.unlink()
        raise OSError(f"the key written to {staged} does not read back")
    return staged


def commit_key_file(usb_dir: str | Path) -> None:
    """The staged key becomes the key file, in one rename."""
    usb = Path(usb_dir)
    os.replace(usb / STAGED_KEY_FILENAME, usb / KEY_FILENAME)


def discard_key_file(usb_dir: str | Path) -> None:
    """Remove a staged key. The key file is not touched."""
    with contextlib.suppress(OSError):
        (Path(usb_dir) / STAGED_KEY_FILENAME).unlink()


def stage_key_verifier(kid: str, secret: bytes) -> None:
    """The gate also accepts this key from now on, beside the one it has."""
    ver = _key_verifier(kid, secret)  # slow scrypt, done before the lock
    _locked_config_update(lambda cfg: cfg.__setitem__("key_next", ver))


def promote_key_verifier() -> bool:
    """The staged key becomes the gate's key. False when none is staged."""
    def swap(cfg):
        if not cfg.get("key_next"):
            return False
        cfg["key"] = cfg.pop("key_next")
    return _locked_config_update(swap) is not False


def discard_key_verifier() -> bool:
    """Forget the staged key. False when none is staged."""
    def drop(cfg):
        if "key_next" not in cfg:
            return False
        del cfg["key_next"]
    return _locked_config_update(drop) is not False


def foreign_key_on(usb_dir: str | Path) -> bool:
    """True when the folder holds a key file that is not a key of this gate.

    Such a file may be the only copy of another installation's secret. It is never written over.
    """
    path = Path(usb_dir) / KEY_FILENAME
    if not path.exists():
        return False
    secret = _read_key_secret(path)
    cfg = load_config()
    return secret is None or not any(
        cfg.get(name) and _check_verifier(secret, cfg[name]) for name in ("key", "key_next"))


def create_physical_key(usb_dir: str | Path, key_id: Optional[str] = None) -> str:
    """Write a first key to *usb_dir* and make it this gate's key. Returns the key id.

    The secret is written only to the key file. The gate keeps a scrypt verifier of it. This is
    for a gate with no key and no vault to keep in step. It refuses a folder that already holds
    a key file. Adding a key to a gate with a vault, and replacing a key, is
    ``gate_admin.enroll_key``.
    """
    usb = Path(usb_dir)
    if not usb.is_dir():
        raise NotADirectoryError(f"USB target is not a directory: {usb}")
    if (usb / KEY_FILENAME).exists():
        raise FileExistsError(f"{usb / KEY_FILENAME} is already there and is not written over")
    kid, secret = key_id or _new_key_id(), secrets.token_bytes(32)
    stage_key_file(usb, kid, secret)
    commit_key_file(usb)
    ver = _key_verifier(kid, secret)
    # Apply under _locked_config_update so this whole-config rewrite can't clobber a concurrent
    # lockout-counter increment with a stale snapshot (SEC lost-update).
    _locked_config_update(lambda cfg: cfg.__setitem__("key", ver))
    log.info("Physical key %s created on %s", kid, place_name(usb))
    return kid


def place_name(folder: str | Path) -> str:
    """Where a key is, as the owner names it: the folder's own name, or a drive's letter for
    the top of a drive. Never the whole path, which holds the user's name."""
    folder = Path(folder)
    return folder.name or folder.anchor or str(folder)


def has_physical_key() -> bool:
    return load_config().get("key") is not None


def _read_key_secret(key_file: Path) -> Optional[bytes]:
    """The secret in a key file, or None when the file is not a key file as this app writes one."""
    try:
        if key_file.stat().st_size > _MAX_KEY_FILE_BYTES:
            return None
        data = parse_bounded_json(read_when_free(key_file))
    except (OSError, ValueError):
        return None
    return _hex(data.get("secret"), _SECRET_BYTES) if type(data) is dict else None


def present_key_files(drives: Optional[list[Path]] = None) -> list[tuple[str, bytes]]:
    """``(key id, secret)`` of every key file on the drives, whichever gate it belongs to.

    For recovery, when the gate file cannot say which key is its own: the vault decides.
    """
    found = []
    for drive in key_folders(drives):
        for name in (KEY_FILENAME, STAGED_KEY_FILENAME):
            path = Path(drive) / name
            secret = _read_key_secret(path)
            if secret is None:
                continue
            kid = parse_bounded_json(path.read_bytes()).get("key_id")
            if type(kid) is str and _KEY_ID.fullmatch(kid):
                found.append((kid, secret))
    return found


def rebuild_config(*, password: Optional[str] = None, key: Optional[tuple[str, bytes]] = None,
                   recovery: Optional[bytes] = None) -> None:
    """Replace the gate file with one made from these factors and nothing else.

    The policy is the default, the counters are zero and the duress wipe is off. The file that
    was there is kept beside it as ``.damaged``. *recovery* is the secret of a recovery code
    that was presented, and it is kept only beside a factor: a code on its own is not a gate.
    """
    if password is None and key is None:
        raise ValueError("a gate needs a factor")
    made = _defaults()
    if password is not None:
        made["password"] = _make_verifier(password_bytes(password))
    if key is not None:
        made["key"] = _key_verifier(*key)
    if recovery is not None:
        made["recovery"] = _make_verifier(recovery)
    path = _config_path()
    with contextlib.suppress(OSError):
        os.replace(path, path.with_name(path.name + ".damaged"))

    def replace(cfg):
        cfg.clear()
        cfg.update(made)
    _locked_config_update(replace)


_DRIVE_REMOVABLE, _DRIVE_FIXED = 2, 3    # as GetDriveTypeW names them

#: What the owner is told about a drive that reports as fixed, wherever such a drive is listed.
FIXED_MARK = "reports as built in"
FIXED_NOTE = ("A drive that reports as built in is fine for a key when it is an external one. On "
              "a drive that stays in this computer the key is always there and proves nothing.")


def _windows_drives() -> list[tuple[Path, int]]:
    """Every drive letter with the type Windows gives it. Empty on any other system."""
    if os.name != "nt":
        return []
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        return _drives_from(k32.GetLogicalDrives(),
                            lambda top: k32.GetDriveTypeW(ctypes.c_wchar_p(top)))
    except Exception as exc:  # pragma: no cover - platform/driver dependent
        log.debug("Windows drive scan failed: %s", exc)
        return []


def _drives_from(bitmask: int, type_of) -> list[tuple[Path, int]]:
    """Every drive letter whose bit *bitmask* sets, as GetLogicalDrives answers, with the type
    *type_of* gives its top folder, as GetDriveTypeW answers."""
    return [(Path(f"{letter}:\\"), type_of(f"{letter}:\\"))
            for i, letter in enumerate(string.ascii_uppercase) if bitmask & (1 << i)]


def _mounted_media() -> list[Path]:
    """The volumes under the media folders of a system that is not Windows, whatever they
    report as."""
    if os.name == "nt":
        return []
    user = os.environ.get("USER") or os.environ.get("LOGNAME") or ""
    found: list[Path] = []
    for base in (Path("/run/media") / user, Path(f"/media/{user}"), Path("/media"),
                 Path("/Volumes")):
        try:
            if base.is_dir():
                found.extend(p for p in base.iterdir() if p.is_dir())
        except OSError:
            continue
    return found


def list_removable_drives() -> list[Path]:
    """Best-effort cross-platform list of mounted REMOVABLE volumes."""
    found = [top for top, kind in _windows_drives() if kind == _DRIVE_REMOVABLE]
    return list(dict.fromkeys(found + _mounted_media()))


def _device(folder: Path) -> Optional[int]:
    """The device a folder is on, read from the nearest folder at or above it that is there.
    None when nothing can be read, as for a drive with no medium in it."""
    for there in (folder, *folder.parents):
        try:
            return os.stat(there).st_dev
        except OSError:
            continue
    return None


def _data_folders() -> list[Path]:
    """Where a key is never looked for beside: Windows, the gate file and the vault."""
    from src.security import vault
    system = os.environ.get("SystemRoot")
    return [*([Path(system)] if system else []), _config_path().parent, vault._dir()]


def list_fixed_key_drives() -> list[Path]:
    """The drives Windows calls fixed that can still hold a key.

    "Fixed" does not mean built in: an external SSD says it, and so do many large sticks. A
    drive on the same volume as Windows, the gate file or the vault is left out, because a key
    beside the data it protects proves nothing. So is a drive that cannot be read.
    """
    beside = {_device(folder) for folder in _data_folders()} | {None}
    return [top for top, kind in _windows_drives()
            if kind == _DRIVE_FIXED and _device(top) not in beside]


class KeyDrive(NamedTuple):
    """A place the app looks for a key in."""
    top: Path
    removable: bool     # False for a drive that reports as fixed


def key_drives() -> list[KeyDrive]:
    """Everywhere the app looks for a key, going by what the system says now. Nothing is
    remembered, so a drive that comes back under another letter is still found."""
    return ([KeyDrive(top, True) for top in list_removable_drives()]
            + [KeyDrive(top, False) for top in list_fixed_key_drives()])


def key_folders(drives: Optional[list[Path]] = None) -> list[Path]:
    """The folders a key is looked for in: *drives* when a caller names them, and every key
    drive when it does not."""
    return list(drives) if drives is not None else [drive.top for drive in key_drives()]


def _present_keys(drives: Optional[list[Path]]) -> list[tuple[Path, bytes]]:
    """Every readable key on the drives, the key file and a staged one, with where it was read."""
    found = []
    for drive in key_folders(drives):
        for name in (KEY_FILENAME, STAGED_KEY_FILENAME):
            secret = _read_key_secret(Path(drive) / name)
            if secret is not None:
                found.append((Path(drive) / name, secret))
    return found


def key_present(drives: Optional[list[Path]] = None) -> bool:
    """True if any *drives* (default: every key drive) hold a key of this gate."""
    return _present_key(drives) is not None


def _present_key(drives: Optional[list[Path]]) -> Optional[tuple[Path, bytes]]:
    """The file a present key of this gate was read from, and its secret. None with no such key.

    While a key is being replaced the gate accepts the new key and the old one, whichever the
    stick holds. The new one is preferred when both are there.
    """
    cfg = load_config()
    if not cfg.get("key"):
        return None
    present = _present_keys(drives)
    for ver in filter(None, (cfg.get("key_next"), cfg["key"])):
        for where, secret in present:
            if _check_verifier(secret, ver):
                return where, secret
    return None


def present_key_secret(drives: Optional[list[Path]] = None) -> Optional[bytes]:
    """The secret of a present key of this gate (for the vault), or None."""
    found = _present_key(drives)
    return found[1] if found else None


def present_key_drive(drives: Optional[list[Path]] = None) -> Optional[KeyDrive]:
    """The drive the present key of this gate is on, or None when no key is present."""
    found = _present_key(drives)
    if found is None:
        return None
    top = found[0].parent
    return KeyDrive(top, top not in list_fixed_key_drives())


def settle_key(drives: Optional[list[Path]] = None) -> Optional[bytes]:
    """Finish or undo a key change that was cut short, and return the present key's secret.

    With a change pending, a present key that matches the new verifier finishes it: a staged file
    takes the key file's place and the new verifier takes the old one's. A present key that
    matches only the old verifier undoes it. With no key present nothing is changed.
    """
    cfg = load_config()
    pending, current = cfg.get("key_next"), cfg.get("key")
    present = _present_keys(drives)
    if not pending:
        for where, secret in present:
            if current and _check_verifier(secret, current):
                if where.name == KEY_FILENAME:
                    # A staged file beside the key in use is what an abandoned attempt left.
                    discard_key_file(where.parent)
                return secret
        return None
    for where, secret in present:
        if _check_verifier(secret, pending):
            if where.name == STAGED_KEY_FILENAME:
                with contextlib.suppress(OSError):
                    commit_key_file(where.parent)
            promote_key_verifier()
            return secret
    for where, secret in present:
        if current and _check_verifier(secret, current):
            discard_key_verifier()
            discard_key_file(where.parent)
            return secret
    return None


class _Verdict(NamedTuple):
    granted: bool
    reason: str
    #: Something was presented and it is wrong: text that is not the password, or a key file
    #: on a drive that is not this gate's. A factor that is simply not there is not that.
    wrong_secret: bool


def _evaluate_policy(cfg: dict, password: Optional[str], drives: Optional[list[Path]]) -> _Verdict:
    policy = cfg.get("policy", DEFAULT_POLICY)
    pw_ok = bool(cfg.get("password")) and password is not None and verify_admin_password(password)
    key_ok = bool(cfg.get("key")) and key_present(drives)
    wrong = (password is not None and not pw_ok) or (
        bool(cfg.get("key")) and not key_ok and bool(_present_keys(drives)))

    if policy == "password":
        return _Verdict(pw_ok, "password ok" if pw_ok else "password required", wrong)
    if policy == "key":
        return _Verdict(key_ok, "key present" if key_ok else "physical key required", wrong)
    if policy == "either":
        ok = pw_ok or key_ok
        return _Verdict(ok, "ok" if ok else "admin password OR physical key required", wrong)
    # both (AND) — only require factors that are actually configured
    need_pw = bool(cfg.get("password"))
    need_key = bool(cfg.get("key"))
    ok = ((pw_ok or not need_pw) and (key_ok or not need_key))
    if ok:
        return _Verdict(True, "ok", wrong)
    missing = []
    if need_pw and not pw_ok:
        missing.append("admin password")
    if need_key and not key_ok:
        missing.append("physical key")
    return _Verdict(False, " + ".join(missing) + " required", wrong)


def key_alone_suffices(drives: Optional[list[Path]] = None) -> bool:
    """True when a key that is in already satisfies the policy, with nothing typed. Nothing is
    counted: this is a look, not an attempt."""
    cfg = load_config()
    return (not cfg.get("__corrupt__") and bool(cfg.get("key"))
            and _evaluate_policy(cfg, None, drives)[0])


# A recovery code is typed where the password is and stands in for every factor, whatever the
# policy: it is for the day the password is forgotten or the key is lost.
#
# A new code does not put the old one out of use at once. It is accepted beside the old one
# (``recovery_next``) from the moment it is made, and the old one is dropped when the user
# confirms that the new one is in hand, or uses it. So nobody is left holding a code that
# stopped working without having been told. src/security/gate_admin.py has the order of the
# writes, which the vault's slots follow.

#: The reason check_access gives when it was a recovery code that opened the gate.
RECOVERY = "recovery code"
_RECOVERY_FIELDS = ("recovery_next", "recovery")


def stage_recovery(secret: bytes) -> None:
    """The gate also accepts this code from now on, beside the one it has. A code that was
    made earlier and never confirmed is replaced."""
    ver = _make_verifier(secret)  # slow scrypt, done before the lock
    _locked_config_update(lambda cfg: cfg.__setitem__("recovery_next", ver))


def promote_recovery() -> bool:
    """The new code becomes the gate's only code. False when none waits to be confirmed."""
    def swap(cfg):
        if "recovery_next" not in cfg:
            return False
        cfg["recovery"] = cfg.pop("recovery_next")
    return _locked_config_update(swap) is not False


def discard_recovery() -> bool:
    """Forget the code that waits to be confirmed. False when there is none."""
    def drop(cfg):
        if "recovery_next" not in cfg:
            return False
        del cfg["recovery_next"]
    return _locked_config_update(drop) is not False


def clear_recovery() -> bool:
    """The gate accepts no recovery code any more. False when it had none."""
    def forget(cfg):
        if not any(name in cfg for name in _RECOVERY_FIELDS):
            return False
        for name in _RECOVERY_FIELDS:
            cfg.pop(name, None)
    return _locked_config_update(forget) is not False


def is_confirmed_recovery(secret: bytes) -> bool:
    """True when *secret* is the recovery code the gate accepts as confirmed."""
    ver = load_config().get("recovery")
    return ver is not None and _check_verifier(secret, ver)


def has_recovery() -> bool:
    """True when the gate accepts a recovery code, confirmed or not."""
    cfg = load_config()
    return any(name in cfg for name in _RECOVERY_FIELDS)


def recovery_pending() -> bool:
    """True when a code was made and has been neither confirmed nor used."""
    return "recovery_next" in load_config()


def recovery_match(typed, cfg: Optional[dict] = None) -> Optional[tuple[str, bytes]]:
    """``(field, secret)`` when *typed* is a recovery code this gate accepts, else None.

    The field is ``recovery_next`` for a code that waits to be confirmed and ``recovery`` for
    the confirmed one.
    """
    cfg = load_config() if cfg is None else cfg
    code = recovery_code.secret(typed)
    if code is None:
        return None
    return next(((name, code) for name in _RECOVERY_FIELDS
                 if name in cfg and _check_verifier(code, cfg[name])), None)


def _take_attempt() -> tuple[Optional[tuple[bool, str]], dict]:
    """Take one attempt from the count before a secret is checked: ``(None, cfg)`` with the
    attempt written, or ``(answer, cfg)`` when the gate answers without checking anything.

    The cooldown test and the write of the attempt are one step under both locks. Checked
    after the costly derivation, as it once was, answers sent together all passed the test
    before the first failure was written, and the number of guesses was set by how many a
    client sent at once. A right answer gives the attempt back when it resets the count."""
    with _STATE_LOCK, _config_file_lock():
        cfg = load_config()
        if cfg.get("__corrupt__"):
            # Present-but-unreadable config: fail closed rather than grant as "unconfigured".
            return (False, "access denied — gate configuration is unreadable/corrupt "
                           "(restore it or reset the gate)"), cfg
        if cfg.get("wiped"):
            # No factor is left to check anything against, and that is not a gate that asks nothing.
            return (False, "access denied: this copy was wiped after failed unlocks"), cfg
        if not (cfg.get("password") or cfg.get("key")):
            return (True, "no gate configured"), cfg
        rem = _lockout_remaining(cfg)
        if rem == 0:
            judged = dict(cfg)
            _count_attempt(cfg)
            save_config(cfg)
            return None, judged
    # Asking again while locked costs nothing, so these are counted and not written one by one.
    audit_trail.note("access_gate_locked", {"remaining_secs": rem}, counted_for="gate")
    return (False, f"locked: too many failed attempts — try again in {rem}s"), cfg


def check_access(password: Optional[str] = None, drives: Optional[list[Path]] = None, *,
                 allow_wipe: bool = True) -> tuple[bool, str]:
    """Evaluate the configured policy with persistent brute-force lockout + opt-in duress wipe.
    Returns ``(granted, reason)``.

    An unconfigured gate grants access (no-op). Every call is a real unlock attempt (the console
    and the dialogs all come here), so the persistent failure counter + cooldown + wipe live
    here, covering all paths and surviving restarts.

    *allow_wipe* is false when the gate is asked again from inside a session that is already
    open, before a change of the gate. A wrong answer there counts toward the cooldown. It does
    not count toward the duress wipe: the vault is open, so a wipe would keep nothing from
    whoever is typing and would cost the owner everything.
    """
    try:
        _restart_a_lockout_from_the_future()
        answered, cfg = _take_attempt()
    except LockNotHeld:
        # The lock file's path and the system's words are in the log; they name the account.
        return False, ("access denied: the gate's settings are in use by another program; "
                       "try again in a moment")
    if answered is not None:
        return answered
    granted, reason, wrong_secret = _evaluate_policy(cfg, password, drives)
    slip = False
    if not granted and password is not None and any(name in cfg for name in _RECOVERY_FIELDS):
        if recovery_match(password, cfg) is not None:
            granted, reason = True, RECOVERY
        else:
            slip = (recovery_code.looks_like_one(password)
                    and recovery_code.secret(password) is None)
    if granted:
        try:
            record_successful_unlock()
        except LockNotHeld:
            # The answer was right and stays right. The count it took is left standing.
            log.exception("the gate's failure count could not be reset after an unlock")
        return True, reason
    # What was typed has the form of a recovery code and its check characters do not match: a
    # slip of the hand. It was tried as the password too, so it counts toward the cooldown like
    # any failure, and nothing is to be had from typing such texts. It does not count toward the
    # duress wipe: a code is typed by someone already locked out, 28 characters by hand, and a
    # slip there must not bring the owner closer to destroying their own data.
    # Toward the wipe counts only a secret that was presented and is wrong. An owner who left
    # the stick at home must not destroy their own data by trying the right password a few times.
    try:
        st = _record_wrong_answer(allow_wipe=allow_wipe and wrong_secret and not slip)
    except LockNotHeld:
        # The attempt itself is counted. What is lost is a step of the duress wipe's count.
        log.exception("the outcome of a wrong gate answer could not be written")
        st = {**lockout_status(), "wipe_triggered": False}
    if slip:
        reason = "that looks like a recovery code with a character mistyped"
    if st.get("wipe_triggered"):
        return False, "access denied — failed-attempt threshold reached; secure wipe triggered"
    if load_config().get("wiped"):
        # The wipe ran and something it names is still there. It is not announced as done.
        return False, ("access denied: the failed-attempt threshold was reached, and the wipe "
                       "could not destroy everything")
    audit_trail.note("access_gate_attempt_failed", {
        "why": reason, "failed_attempts": st["failed_attempts"],
        **({"locked_for": st["remaining_secs"]} if st["locked"] else {}),
        **({} if allow_wipe else {"in_session": True})})
    extra = f" (failed: {st['failed_attempts']})"
    if st["locked"]:
        extra += f"; locked for {st['remaining_secs']}s"
    return False, reason + extra
