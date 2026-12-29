"""The one place that reads and writes the upload keys.

A computer with an encrypted vault keeps them there. One without a vault keeps them in the
settings file, in the clear. No caller but a provider and the scrubber of replies is given a
key's value, and nothing here says how long a key is or how it ends.
"""
from __future__ import annotations

import json
import logging
import os
import stat
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from src.config import settings
from src.core import wardrive_upload
from src.core.storage import paths
from src.security import access_gate, physical_key, vault
from src.security.macro_storage_owner import StorageBusy, StorageUnavailable

log = logging.getLogger(__name__)

SERVICES = ("wigle", "wdgwars", "wardrift")
LABELS = {"wigle": "WiGLE", "wdgwars": "WDG Wars", "wardrift": "Wardrift"}
FIELDS = {"wigle": "wigle_token", "wdgwars": "wdgwars_token", "wardrift": "wardrift_key"}
ENTRY = "upload_keys"
SHORTEST = 4
LOCKED = "Locked. Unlock the app to upload."
IN_DOUBT = "The key may or may not have been changed. Reload to check."

State = Literal["set", "none", "closed", "unreadable", "unknown"]
Place = Literal["locked", "open", "file"]


@dataclass(frozen=True)
class Held:
    state: State
    place: Place | None = None
    also_in_file: bool = False
    #: What the file still holds there is not the key in the vault.
    differs: bool = False


class KeysKept(Exception):
    """Nothing was changed. The message says why, in words for the person."""


class KeysBusy(KeysKept):
    """The storage lock is held elsewhere."""


class KeysClosed(KeysKept):
    """This computer has a vault and this session cannot use it, so a key has no safe place."""


class KeysInDoubt(Exception):
    """A write may or may not have happened."""


_BUSY = "The app's storage is in use. Nothing was changed. Try again."
_CLOSED = "Locked. Unlock the app to change this key. Nothing was changed."
_DAMAGED = "The app's encrypted storage could not be read. Nothing was changed."

#: The entry as it was last decrypted: the handle, the data file's mark, the keys.
_opened: tuple[vault.Vault, tuple[int, int] | None, dict] | None = None


def _mark() -> tuple[int, int] | None:
    try:
        info = vault._data_path().stat()
    except FileNotFoundError:
        return None
    return info.st_mtime_ns, info.st_size


def _entry(handle: vault.Vault) -> dict:
    global _opened
    mark = _mark()
    held = _opened
    if held is not None and held[0] is handle and held[1] == mark:
        return held[2]
    _opened = None
    entry = handle.get(ENTRY, {})
    if type(entry) is not dict:
        raise ValueError("not the upload keys")
    _opened = handle, mark, entry
    return entry


def _in_vault(service: str) -> tuple[State, str]:
    global _opened
    if not vault.exists():
        return "none", ""
    handle = access_gate.get_current_vault()
    if handle is None or not handle.is_current():
        _opened = None
        return "closed", ""
    try:
        value = _entry(handle).get(service, "")
    except (OSError, ValueError):
        return "unreadable", ""
    if not isinstance(value, str):
        return "unreadable", ""
    return ("set" if value else "none"), value


def _in_file(service: str) -> tuple[State, str | tuple[str, bytes]]:
    """The settings member as the app would use it. One that was refused comes back as its name
    and digest, so that two refused ones can be told apart."""
    reading = settings.read_settings()
    name = "uploads" if "uploads" in reading.rejected else f"uploads.{FIELDS[service]}"
    if name in reading.rejected:
        value = name, reading.digests[name]
        state: State = "unreadable"
    else:
        value = reading.values["uploads"][FIELDS[service]].strip()
        state = "set" if value else "none"
    if (settings.recovery_outcome() or {}).get("state") == "run_only":
        state = "unknown"
    return state, value


def _left_in_file(service: str) -> bool:
    """Whether the file itself, as last read, holds anything there. An edit that waits in memory
    for a file that cannot be written has not removed the copy on disk."""
    saved = settings._LAST_SETTINGS.get(paths.file("settings"), {}).get("uploads", {})
    left = saved.get(FIELDS[service]) if isinstance(saved, dict) else saved
    return bool(left.strip() if isinstance(left, str) else left)


def _look(service: str) -> tuple[Held, str]:
    # A move holds this lock from the copy to the blanking, so a reader finds the key in one
    # place or the other and never in neither.
    with settings._WRITE_LOCK:
        locked, value = _in_vault(service)
        filed, copy = _in_file(service)
        left = _left_in_file(service)
    if locked == "set":
        return Held("set", _guard(), left, left and filed != "none" and copy != value), value
    # A key that only waits in memory for the settings file still holds until the app closes.
    in_use = copy if isinstance(copy, str) else ""
    if filed == "set":
        return Held("set", "file"), in_use
    return Held(filed if locked == "none" else locked), in_use


def _guard() -> Place:
    return "locked" if physical_key.is_configured() else "open"


def free() -> bool:
    """Whether a key can be read within half a second. Every reader of the settings holds their
    lock for a moment; a writer can hold it for as long as its file takes."""
    if not settings._WRITE_LOCK.acquire(timeout=0.5):
        return False
    settings._WRITE_LOCK.release()
    return True


def kept(service: str) -> Held:
    return _look(service)[0]


def key(service: str) -> str:
    """The key to send with, or "" when none can be read now."""
    return _look(service)[1]


def seen(service: str) -> tuple[Held, object]:
    """Changes whenever the key, its state or its place does. For a comparison in memory only:
    it holds the key."""
    with settings._WRITE_LOCK:
        found, value = _look(service)
        return found, value or _in_file(service)[1]


def in_vault() -> tuple[str, ...]:
    """Every key the vault holds, for a scrubber that reads the settings file itself. Raises
    :class:`KeysClosed` when there is a vault and it cannot be read now."""
    found = []
    for service in SERVICES:
        state, value = _in_vault(service)
        if state not in ("set", "none"):
            raise KeysClosed(_CLOSED if state == "closed" else _DAMAGED)
        found += [value] if value else []
    return tuple(found)


def home() -> Place | None:
    """Where a key saved now would lie, or None while the vault is closed."""
    if not vault.exists():
        return "file"
    handle = access_gate.get_current_vault()
    return _guard() if handle is not None and handle.is_current() else None


def problem(label: str, value: str) -> str:
    """Why *value* cannot be a key, or "" when it can."""
    if len(value.strip()) < SHORTEST or wardrive_upload._key_problem(label, value):
        return f"A {label} key is one line without spaces, 4 to 200 characters."
    return ""


@contextmanager
def _changing() -> Iterator[vault.Vault | None]:
    """The open vault, or None on a computer without one, with nobody else writing.

    The settings lock comes first and the storage lock is never waited for: every reader of the
    settings, a stop among them, would wait along with it.
    """
    with settings._WRITE_LOCK, ExitStack() as held:
        if not vault.exists():
            yield None
            return
        try:
            handle = held.enter_context(access_gate.vault_session(wait=False))
        except StorageBusy:
            raise KeysBusy(_BUSY) from None
        except StorageUnavailable:
            raise KeysClosed(_CLOSED) from None
        if handle is None or not handle.is_current():
            raise KeysClosed(_CLOSED)
        yield handle


def _put(handle: vault.Vault, service: str, value: str) -> None:
    """Write one key to the vault and read it back. An empty *value* removes it."""
    global _opened
    try:
        before = _entry(handle)
    except (OSError, ValueError):
        raise KeysClosed(_DAMAGED) from None
    after = {name: held for name, held in before.items() if name != service}
    if value:
        after[service] = value
    if after == before:
        return
    try:
        handle.set(ENTRY, after)
    except Exception as exc:
        # The words of the error may hold what was being written.
        log.error("Writing the upload keys to the vault raised %s", type(exc).__name__)
    _opened = None
    try:
        now = _entry(handle)
    except (OSError, ValueError):
        raise KeysInDoubt from None
    if now == before:
        raise KeysKept("The app's encrypted storage could not be written. "
                       "The earlier choice holds.")
    if now != after:
        raise KeysInDoubt


def _put_in_file(service: str, value: str) -> None:
    before = _in_file(service)
    try:
        settings.patch_settings({"uploads": {FIELDS[service]: value}})
    except Exception as exc:
        log.error("Writing an upload key to the settings raised %s", type(exc).__name__)
        # A replacement may have succeeded even though its caller saw an error.
        try:
            unchanged = _in_file(service) == before
        except Exception:
            raise KeysInDoubt from None
        if unchanged:
            raise KeysKept("The settings file could not be written. "
                           "The earlier choice holds.") from None
        raise KeysInDoubt from None


def _clear_file(service: str) -> None:
    """Blank the file's copy of a key that the vault holds. A refusal costs nothing but the copy
    that stays, and ``kept`` says so."""
    if _left_in_file(service) or _in_file(service)[1]:
        try:
            _put_in_file(service, "")
        except (KeysKept, KeysInDoubt):
            log.warning("A copy of the %s key is still in the settings file", LABELS[service])


def save(service: str, value: str) -> Held:
    value = value.strip()
    refused = problem(LABELS[service], value)
    if refused:
        raise ValueError(refused)
    with _changing() as handle:
        if handle is None:
            _put_in_file(service, value)
        else:
            _put(handle, service, value)
            _clear_file(service)
        return kept(service)


def forget(service: str) -> Held:
    with _changing() as handle:
        held = False
        if handle is not None:
            held = _in_vault(service)[0] != "none"
            _put(handle, service, "")
        if _left_in_file(service) or _in_file(service)[1]:
            try:
                _put_in_file(service, "")
            except KeysKept:
                if held:
                    raise KeysInDoubt from None
                raise
        return kept(service)


def move(service: str) -> Held:
    """Take the file's key into the vault. Between the copy and the blanking both hold it."""
    with _changing() as handle:
        if handle is None:
            raise KeysKept("There is no locked storage on this computer. Nothing was changed.")
        if _in_vault(service)[0] != "set":
            state, value = _in_file(service)
            if state != "set":
                raise KeysKept(f"There is no {LABELS[service]} key to move. "
                               "Nothing was changed.")
            _put(handle, service, value)
        _clear_file(service)
        return kept(service)


def settle() -> tuple[str, ...]:
    """Move every key an older version left in the file, when the vault is open. Otherwise the
    panel offers it."""
    moved = []
    for service in SERVICES:
        try:
            with _changing() as handle:
                state, value = _in_file(service)
                held = _in_vault(service)[1]
                # A person who went back to an older version may have saved a newer key there.
                # Only that person can tell which of the two to keep.
                if handle is None or state != "set" or held not in ("", value):
                    continue
                if not move(service).also_in_file:
                    moved.append(service)
        except (KeysKept, KeysInDoubt):
            continue
    if moved:
        log.info("Upload keys moved into the vault: %s", ", ".join(LABELS[name] for name in moved))
    return tuple(moved)


def _may_hold(file: Path) -> bool:
    """Whether a settings file, or what is left of one, may hold a key."""
    try:
        raw = file.read_bytes()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    try:
        saved = json.loads(raw)
    except (ValueError, RecursionError):
        saved = None
    if not isinstance(saved, dict):
        return any(field.encode() in raw for field in FIELDS.values())
    uploads = saved.get("uploads")
    return bool(any(uploads.get(field) for field in FIELDS.values())
                if isinstance(uploads, dict) else uploads)


def _settings_names() -> tuple[Path, Path, Path]:
    """The settings, the second name of an old copy, and the temp file they are written through."""
    main = paths.file("settings")
    return (main, main.with_name(main.name + physical_key.SECOND_NAME),
            main.with_suffix(".json.tmp"))


def files_with_a_key() -> list[Path]:
    """Every file in the clear that may hold a key: the settings, the temp file of a write that
    failed, and the copies set aside because they could not be read. A file that cannot be looked
    at is among them, and so is the folder when it cannot be listed: neither is known to be
    clean."""
    main, *others = _settings_names()
    unknown = []
    try:
        names = {main.parent / name for name in os.listdir(main.parent)
                 if name.lower().startswith(main.stem + ".")}
    except FileNotFoundError:
        return []
    except OSError:
        names, unknown = {main, *others}, [main.parent]
    found = []
    for file in sorted(names):
        try:
            if stat.S_ISDIR(os.stat(file).st_mode):
                continue
        except FileNotFoundError:
            continue
        except OSError:
            found.append(file)
            continue
        if _may_hold(file):
            found.append(file)
    return found + unknown


def strip_settings(destroy: Callable[[Path], bool]) -> None:
    """For the duress wipe: write the settings again without the keys. The old file is left under
    its second name, still with them, for the caller to overwrite and delete.

    *destroy* overwrites and deletes a file. The other copies go by it first: a write goes through
    two of their names and would replace what lies there without overwriting it. When one of those
    two stays, nothing is written. A wipe that was cut off between the two files left only the
    second name, so it is read then.
    """
    main, second, temp = _settings_names()
    with settings._WRITE_LOCK:
        whole = main.exists()
        source = main if whole else second
        for file in files_with_a_key():
            if file not in (source, main.parent):
                destroy(file)
        if not _may_hold(source) or any(_may_hold(file) for file in {second, temp} - {source}):
            return
        saved = json.loads(source.read_bytes())
        uploads = saved.get("uploads")
        if isinstance(uploads, dict):
            for field in FIELDS.values():
                uploads.pop(field, None)
        else:
            saved.pop("uploads", None)
        if whole:
            os.replace(main, second)
        settings._commit(main, saved)
