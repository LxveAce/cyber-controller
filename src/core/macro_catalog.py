"""The saved macros as one catalog: list, read, create, change, rename and delete.

A macro lives in one of two stores. ``plain`` is a JSON file in the recorder's macros folder.
``secure`` is an entry in the encrypted container, used for new macros while "Encrypt saved
macros" is on and the gate is unlocked. The file format is the one the recorder has always
written. Nothing here plays or records a macro: that stays in :mod:`src.core.macro_recorder`.

An entry's ``id`` is its store and its file stem. Its ``revision`` is the SHA-256 of the bytes
on disk, so a save can tell that the file changed since the caller read it.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from typing import Any, Iterator

from src.core.macro_recorder import (
    MAX_DELAY_MS,
    MAX_STEPS,
    Macro,
    MacroRecorder,
    file_stem,
    is_offensive_macro,
    missing_variables,
)

log = logging.getLogger(__name__)

MAX_NAME = 64
MAX_DESCRIPTION = 512
MAX_PROTOCOL = 64
MAX_COMMAND = 256
MAX_EXPECTED = 256
MAX_FILE_BYTES = 256 * 1024

_ID = re.compile(r"(plain|secure):([\w\-]{1,200})")
_STEP_KEYS = {"command", "delay_ms", "expected_response"}
_REQUEST_KEYS = {"name", "description", "device_protocol", "steps"}
_STORED_KEYS = _REQUEST_KEYS | {"created_at"}


class MacroInvalid(ValueError):
    """A macro that breaks a rule. ``field`` is the path of what is wrong, such as
    ``steps[2].command``."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field, self.message = field, message


class MacroNotFound(LookupError):
    """No macro has this id."""


class MacroNameTaken(RuntimeError):
    """Another macro already has the file name this name gives."""


class MacroChanged(RuntimeError):
    """The macro on disk is not the one the caller read."""


class MacroLocked(RuntimeError):
    """The macro belongs in the encrypted store and the gate is locked."""


@dataclass(frozen=True)
class Entry:
    id: str
    store: str
    revision: str
    name: str
    description: str
    device_protocol: str
    steps: int
    variables: tuple[str, ...]
    dangerous: bool
    starter: bool

    def to_json(self) -> dict[str, Any]:
        return {**asdict(self), "variables": list(self.variables)}


def _text(value: object, field: str, limit: int, *, required: bool = False,
          lines: bool = False) -> str:
    if not isinstance(value, str):
        raise MacroInvalid(field, "This must be text.")
    allowed = "\n\t" if lines else ""
    if any((ord(c) < 32 or ord(c) == 127) and c not in allowed for c in value):
        raise MacroInvalid(field, "This must not contain control characters.")
    if len(value) > limit:
        raise MacroInvalid(field, f"This can be at most {limit} characters.")
    if required and not value.strip():
        raise MacroInvalid(field, "This cannot be empty.")
    return value


def validate(data: object, *, stored: bool = False) -> dict[str, Any]:
    """Check a macro against every rule and return it in the stored shape, without
    ``created_at``. *stored* is for a file read back from disk, which carries that key."""
    if not isinstance(data, dict):
        raise MacroInvalid("macro", "The macro must be an object.")
    unknown = sorted(str(key) for key in set(data) - (_STORED_KEYS if stored else _REQUEST_KEYS))
    if unknown:
        raise MacroInvalid(unknown[0][:80], "This field is not part of a macro.")
    name = _text(data.get("name"), "name", 4096, required=True).strip()
    if len(name) > MAX_NAME:
        raise MacroInvalid("name", f"This can be at most {MAX_NAME} characters.")
    description = _text(data.get("description", ""), "description", MAX_DESCRIPTION, lines=True)
    # A label, not a registry key: the bundled starters carry detected firmware names such as
    # "ghostesp" and the marker "marauder-attack". Playback judges danger by the port it runs on.
    protocol = _text(data.get("device_protocol", ""), "device_protocol", MAX_PROTOCOL)
    steps = data.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
        raise MacroInvalid("steps", f"A macro has 1 to {MAX_STEPS} steps.")
    clean = []
    for index, step in enumerate(steps):
        at = f"steps[{index}]"
        if not isinstance(step, dict):
            raise MacroInvalid(at, "A step must be an object.")
        extra = sorted(str(key) for key in set(step) - _STEP_KEYS)
        if extra:
            raise MacroInvalid(f"{at}.{extra[0][:80]}", "This field is not part of a step.")
        command = _text(step.get("command"), f"{at}.command", MAX_COMMAND, required=True)
        delay = step.get("delay_ms", 0)
        if type(delay) is not int or not 0 <= delay <= MAX_DELAY_MS:
            raise MacroInvalid(
                f"{at}.delay_ms",
                f"The delay is a whole number of milliseconds from 0 to {MAX_DELAY_MS}.")
        expected = _text(step.get("expected_response", ""), f"{at}.expected_response",
                         MAX_EXPECTED)
        try:
            re.compile(expected)
        except re.error:
            raise MacroInvalid(f"{at}.expected_response",
                               "This is not a valid pattern.") from None
        clean.append({"command": command, "delay_ms": delay, "expected_response": expected})
    return {"name": name, "description": description, "device_protocol": protocol, "steps": clean}


def _new_stem(name: str) -> str:
    """The file stem a new or renamed macro gets. A name Windows reserves for a device is
    refused on every system, so a macro folder can be carried from one to another."""
    stem = file_stem(name)
    if PureWindowsPath(stem).is_reserved():
        raise MacroInvalid("name", "Windows reserves this name. Choose another.")
    return stem


def _revision(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()


def _atomic_write(path: Path, blob: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(blob)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class MacroCatalog:
    """Both stores behind one set of operations, for the folder of *recorder*."""

    def __init__(self, recorder: MacroRecorder) -> None:
        self._recorder = recorder
        self._lock = threading.RLock()

    @property
    def macros_dir(self) -> Path:
        return Path(self._recorder.macros_dir)

    # ── where things are ─────────────────────────────────────────────

    @staticmethod
    def _split(entry_id: object) -> tuple[str, str]:
        match = _ID.fullmatch(entry_id) if isinstance(entry_id, str) else None
        if match is None or PureWindowsPath(match.group(2)).is_reserved():
            raise MacroNotFound(str(entry_id)[:80])
        return match.group(1), match.group(2)

    def _path(self, store: str, stem: str) -> Path:
        if store == "plain":
            return self.macros_dir / f"{stem}.json"
        from src.security import secure_store

        return secure_store.entry_path("macros", stem)

    @staticmethod
    def encrypting() -> bool:
        """True while new macros belong in the encrypted store."""
        from src.security import secure_store

        return secure_store.enabled()

    @staticmethod
    def unlocked() -> bool:
        """True while the encrypted store can be read and written."""
        from src.security import secure_store

        return secure_store.available()

    # ── reading ──────────────────────────────────────────────────────

    def _read(self, store: str, stem: str) -> tuple[bytes, dict[str, Any]]:
        """The bytes on disk and the macro they hold. Raises MacroNotFound, MacroLocked, or
        MacroInvalid for a file that does not hold a valid macro."""
        path = self._path(store, stem)
        if store == "secure" and not self.unlocked():
            raise MacroLocked(f"{store}:{stem}")
        try:
            # Under the lock a save holds: on Windows a file that is open for reading cannot
            # be replaced, so a read must not overlap the replace of a save.
            with self._lock:
                if path.stat().st_size > MAX_FILE_BYTES:
                    raise MacroInvalid("file", "The file is too large to be a macro.")
                blob = path.read_bytes()
        except FileNotFoundError:
            raise MacroNotFound(f"{store}:{stem}") from None
        except OSError:
            raise MacroInvalid("file", "The file could not be read.") from None
        if store == "plain":
            try:
                data = json.loads(blob.decode("utf-8"))
            except ValueError:
                raise MacroInvalid("file", "The file is not valid JSON.") from None
        else:
            from src.security import secure_store

            try:
                data = secure_store.decrypt(blob)
            except ValueError:
                raise MacroInvalid("file", "The entry could not be decrypted.") from None
            if data is None:
                raise MacroLocked(f"{store}:{stem}")
        created = data.get("created_at") if isinstance(data, dict) else None
        macro = validate(data, stored=True)
        macro["created_at"] = created if isinstance(created, str) else ""
        return blob, macro

    def _entry(self, store: str, stem: str, blob: bytes, macro: dict[str, Any],
               starters: set[str]) -> Entry:
        as_macro = Macro.from_dict(macro)
        return Entry(
            id=f"{store}:{stem}", store=store, revision=_revision(blob), name=macro["name"],
            description=macro["description"], device_protocol=macro["device_protocol"],
            steps=len(macro["steps"]), variables=tuple(missing_variables(as_macro, None)),
            dangerous=is_offensive_macro(as_macro),
            starter=store == "plain" and f"{stem}.json" in starters)

    def listing(self) -> tuple[list[Entry], list[dict[str, str]]]:
        """Every valid macro in both stores, and the files left out, each with the reason."""
        entries: list[Entry] = []
        skipped: list[dict[str, str]] = []
        starters = self._recorder.seeded_names()
        found: list[tuple[str, str, str]] = []
        folder = self.macros_dir
        if folder.is_dir():
            found += [("plain", f.stem, f.name) for f in sorted(folder.glob("*.json"))
                      if not f.name.startswith(".")]
        try:
            if self.unlocked():
                from src.security import secure_store

                found += [("secure", name, name + ".enc")
                          for name in secure_store.list_names("macros")]
        except Exception:  # noqa: BLE001 -- a broken container must not hide the plain macros
            log.warning("the encrypted macros could not be listed", exc_info=True)
            skipped.append({"file": "encrypted store",
                            "reason": "The encrypted macros could not be listed."})
        for store, stem, filename in found:
            try:
                self._split(f"{store}:{stem}")
            except MacroNotFound:
                skipped.append({"file": filename,
                                "reason": "The file name is not one the app can use."})
                continue
            try:
                blob, macro = self._read(store, stem)
            except MacroInvalid as invalid:
                where = "" if invalid.field in ("file", "macro") else f" ({invalid.field})"
                skipped.append({"file": filename, "reason": invalid.message + where})
            except (MacroNotFound, MacroLocked):
                continue  # gone, or locked, since the folder was listed
            else:
                entries.append(self._entry(store, stem, blob, macro, starters))
        return entries, skipped

    def get(self, entry_id: object) -> tuple[Entry, dict[str, Any]]:
        store, stem = self._split(entry_id)
        blob, macro = self._read(store, stem)
        return self._entry(store, stem, blob, macro, self._recorder.seeded_names()), macro

    # ── writing ──────────────────────────────────────────────────────

    @contextmanager
    def _held(self, store: str) -> Iterator[None]:
        """The catalog's lock for the body, with the storage lock when the encrypted store is
        the one being written."""
        with self._lock:
            if store != "secure":
                yield
                return
            from src.security.macro_storage_owner import storage_fence

            with storage_fence():
                yield

    def _write(self, store: str, stem: str, macro: dict[str, Any]) -> None:
        if store == "plain":
            _atomic_write(self._path(store, stem), json.dumps(macro, indent=2).encode("utf-8"))
            return
        from src.security import secure_store
        from src.security.macro_storage_owner import StorageUnavailable

        try:
            secure_store.save("macros", stem, macro)
        except StorageUnavailable:
            raise
        except RuntimeError:
            # The gate locked between the check and the save.
            raise MacroLocked(f"{store}:{stem}") from None

    def _remove(self, store: str, stem: str) -> None:
        path = self._path(store, stem)
        if store == "plain":
            path.unlink(missing_ok=True)
            return
        from src.security.physical_key import _secure_delete

        if not _secure_delete(path):
            raise OSError(f"the encrypted entry {stem} could not be removed")

    def _unchanged(self, store: str, stem: str, revision: object) -> dict[str, Any]:
        """The macro on disk, if it is still the one with *revision*."""
        try:
            blob, macro = self._read(store, stem)
        except MacroInvalid:
            # The file held a valid macro when the caller read it, so it has changed since.
            raise MacroChanged(f"{store}:{stem}") from None
        if not isinstance(revision, str) or _revision(blob) != revision:
            raise MacroChanged(f"{store}:{stem}")
        return macro

    def create(self, data: object) -> Entry:
        macro = validate(data)
        stem = _new_stem(macro["name"])
        store = "plain"
        if self.encrypting():
            if not self.unlocked():
                raise MacroLocked("secure")
            store = "secure"
        with self._held(store):
            if os.path.lexists(self._path(store, stem)):
                raise MacroNameTaken(macro["name"])
            macro["created_at"] = datetime.now(timezone.utc).isoformat()
            self._write(store, stem, macro)
            return self.get(f"{store}:{stem}")[0]

    def update(self, entry_id: object, data: object, revision: object) -> Entry:
        """Replace a macro. It stays in its store, and in its file unless the name changed."""
        store, stem = self._split(entry_id)
        macro = validate(data)
        with self._held(store):
            current = self._unchanged(store, stem, revision)
            target = stem
            if file_stem(macro["name"]) != file_stem(current["name"]):
                target = _new_stem(macro["name"])
                if target != stem and os.path.lexists(self._path(store, target)):
                    raise MacroNameTaken(macro["name"])
            macro["created_at"] = current["created_at"] or datetime.now(timezone.utc).isoformat()
            self._write(store, target, macro)
            if target != stem:
                self._remove(store, stem)
            return self.get(f"{store}:{target}")[0]

    def delete(self, entry_id: object, revision: object) -> None:
        store, stem = self._split(entry_id)
        with self._held(store):
            self._unchanged(store, stem, revision)
            self._remove(store, stem)
