"""Catalog saved macros in the recorder's JSON format. Plain macros live in the recorder's
folder. New macros go into the secure container when encryption is on and the gate is
unlocked. Recording and playback belong to macro_recorder.

An id combines store and file stem. The revision is the SHA-256 of the stored bytes so saves
can detect changes since the last read.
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
    LEGACY_WARNING,
    MAX_DELAY_MS,
    MAX_PATTERN,
    MAX_STEPS,
    Macro,
    MacroRecorder,
    file_stem,
    is_offensive_macro,
    missing_variables,
    pattern_refusal,
)

log = logging.getLogger(__name__)

MAX_NAME = 64
MAX_DESCRIPTION = 512
MAX_PROTOCOL = 64
MAX_COMMAND = 256
MAX_EXPECTED = MAX_PATTERN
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


class MacroStoreChanged(RuntimeError):
    """New macros no longer go to the store the caller was shown."""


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
    warning: str = ""

    def to_json(self) -> dict[str, Any]:
        data = asdict(self)
        data["variables"] = list(self.variables)
        if not self.warning:
            data.pop("warning")
        return data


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
        refusal = pattern_refusal(expected)
        if refusal:
            raise MacroInvalid(f"{at}.expected_response", refusal)
        clean.append({"command": command, "delay_ms": delay, "expected_response": expected})
    return {"name": name, "description": description, "device_protocol": protocol, "steps": clean}


def _new_stem(name: str) -> str:
    """The file stem a new or renamed macro gets. A name Windows reserves for a device is
    refused on every system, so a macro folder can be carried from one to another."""
    stem = file_stem(name)
    if PureWindowsPath(stem).is_reserved():
        raise MacroInvalid("name", "Windows reserves this name. Choose another.")
    return stem


def _with_inputs(macro: dict[str, Any]) -> dict[str, Any]:
    saved = Macro.from_dict(macro).to_dict()
    if saved != macro:
        # A short value may expand beyond the editor's limit.
        validate(saved, stored=True)
    return saved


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

        return secure_store.opened()

    def _read(self, store: str, stem: str) -> tuple[bytes, dict[str, Any], str]:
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
        preview = _with_inputs(macro)
        return blob, preview, LEGACY_WARNING if preview != macro else ""

    def _entry(self, store: str, stem: str, blob: bytes, macro: dict[str, Any],
               warning: str, starters: set[str]) -> Entry:
        as_macro = Macro.from_dict(macro)
        return Entry(
            id=f"{store}:{stem}", store=store, revision=_revision(blob), name=macro["name"],
            description=macro["description"], device_protocol=macro["device_protocol"],
            steps=len(macro["steps"]), variables=tuple(missing_variables(as_macro, None)),
            dangerous=is_offensive_macro(as_macro),
            warning=warning,
            starter=store == "plain" and f"{stem}.json" in starters)

    def listing(self) -> tuple[list[Entry], list[dict[str, str]]]:
        """Every valid macro in both stores, and the files left out, each with the reason."""
        from src.security import secure_store

        entries: list[Entry] = []
        skipped: list[dict[str, str]] = []
        secure_skipped: list[dict[str, str]] = []
        starters = self._recorder.seeded_names()
        found: list[tuple[str, str, str]] = []
        folder = self.macros_dir
        if folder.is_dir():
            found += [("plain", f.stem, f.name) for f in sorted(folder.glob("*.json"))
                      if not f.name.startswith(".")]
        count = secure_store.macro_files()
        try:
            unlocked = self.unlocked()
            if unlocked:
                found += [("secure", name, name + ".enc")
                          for name in secure_store.list_names("macros")]
        except Exception:  # noqa: BLE001 -- a broken container must not hide the plain macros
            log.warning("the encrypted macros could not be listed", exc_info=True)
            count = None
        for store, stem, filename in found:
            failures = secure_skipped if store == "secure" else skipped
            try:
                self._split(f"{store}:{stem}")
            except MacroNotFound:
                failures.append({"file": filename,
                                 "reason": "The file name is not one the app can use."})
                continue
            try:
                blob, macro, warning = self._read(store, stem)
            except MacroInvalid as invalid:
                where = "" if invalid.field in ("file", "macro") else f" ({invalid.field})"
                failures.append({"file": filename, "reason": invalid.message + where})
            except (MacroNotFound, MacroLocked):
                continue  # gone, or locked, since the folder was listed
            else:
                entries.append(self._entry(store, stem, blob, macro, warning, starters))
        if count is None:
            skipped.append({"file": "encrypted store",
                            "reason": "The encrypted macros could not be listed."})
        elif count and not any(entry.store == "secure" for entry in entries):
            what = "1 encrypted macro" if count == 1 else f"{count} encrypted macros"
            if unlocked:
                reason = (f"{what} cannot be opened with the access gate as it is now. "
                          "Nothing was deleted.")
            else:
                verb = "is" if count == 1 else "are"
                reason = f"{what} {verb} hidden until the access gate is unlocked."
            skipped.append({"file": "encrypted store", "reason": reason})
        else:
            skipped.extend(secure_skipped)
        return entries, skipped

    def get(self, entry_id: object) -> tuple[Entry, dict[str, Any]]:
        store, stem = self._split(entry_id)
        blob, macro, warning = self._read(store, stem)
        if warning:
            log.warning(LEGACY_WARNING)
        return self._entry(store, stem, blob, macro, warning, self._recorder.seeded_names()), macro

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
        macro = _with_inputs(macro)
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
            blob, macro, _warning = self._read(store, stem)
        except MacroInvalid:
            # The file held a valid macro when the caller read it, so it has changed since.
            raise MacroChanged(f"{store}:{stem}") from None
        if not isinstance(revision, str) or _revision(blob) != revision:
            raise MacroChanged(f"{store}:{stem}")
        return macro

    def create(self, data: object, store: object = None) -> Entry:
        """Save a new macro where the setting says. *store* is the one the caller was shown: a
        condition, not a choice, or a request could get round the setting."""
        macro = validate(data)
        if store not in (None, "plain", "secure"):
            raise MacroInvalid("store", "This must be plain or secure.")
        stem = _new_stem(macro["name"])
        # Read once. A second reading could differ from the one that was checked.
        picked = "secure" if self.encrypting() else "plain"
        if store is not None and store != picked:
            raise MacroStoreChanged(picked)
        if picked == "secure" and not self.unlocked():
            raise MacroLocked("secure")
        with self._held(picked):
            if os.path.lexists(self._path(picked, stem)):
                raise MacroNameTaken(macro["name"])
            macro["created_at"] = datetime.now(timezone.utc).isoformat()
            self._write(picked, stem, macro)
            return self.get(f"{picked}:{stem}")[0]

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
