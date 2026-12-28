"""Read settings with defaults and keep the JSON private to the current account."""

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import logging
import os
import stat
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from pathlib import Path
from typing import Any

from src.config.settings_schema import (
    BY_NAME,
    DEFAULTS,
    SETTINGS,
    Setting,
    SettingsView,
    older,
    settled,
)
from src.core.storage import paths
from src.security.win_acl import owner_only, secure_dir

log = logging.getLogger(__name__)


# Coordinates reads and writes inside this process. Other processes and callers holding an old
# full snapshot still need their own conflict handling.
_WRITE_LOCK = threading.RLock()


class UnconfirmedSettings(SettingsView):
    """Defaults and temporary changes before the first successful read of this file."""

    message = "Your settings could not be read just now. Nothing was changed. Try again."


class MapEdits(dict[str, Any]):
    """Entries to update in a settings patch. An ordinary dict replaces the entire map."""

    def apply(self, target: dict[str, Any]) -> None:
        for key, value in self.items():
            previous = target.get(key)
            if isinstance(previous, dict) and isinstance(value, dict):
                previous.update(value)
            else:
                target[key] = value


def _deep_merge(base: dict[str, Any], override: dict[str, Any], *,
                pending: bool = False, follow: Iterable[Setting] = ()) -> dict[str, Any]:
    """Return a new dict with override applied one level deep. Missing section keys keep
    their defaults. Preserve unknown top-level keys for forward compatibility.
    """
    merged = copy.deepcopy(base)
    for row in follow:
        fields = merged.get(row.section) if row.section else merged
        if isinstance(fields, dict) and row.key in fields:
            del fields[row.key]
            if row.section and not fields:
                del merged[row.section]
    for key, changes in override.items():
        section = merged.get(key)
        if not isinstance(changes, dict):
            # Ignore malformed sections such as a null serial setting.
            if not isinstance(section, dict) or isinstance(DEFAULTS.get(key), bool):
                merged[key] = changes
            continue
        if not isinstance(section, dict):
            section = merged[key] = {}
        for field, value in changes.items():
            if not isinstance(value, MapEdits):
                section[field] = value
            elif isinstance(section.get(field), dict):
                value.apply(section[field])
            elif pending and field not in section:
                # A later read may reveal neighbors that were hidden by a refusal.
                section[field] = value
            else:
                section[field] = dict(value)
    return merged


def _defaults_copy() -> dict[str, Any]:
    """Return independent settings, including the lists and maps inside sections."""
    return copy.deepcopy(DEFAULTS)


#: What ``_read_saved`` gives for a file that is not a JSON object.
_UNREADABLE = object()

#: What ``_read_saved`` gives when the system refuses to open the file.
_REFUSED = object()

#: For each settings file that this run set aside, the name it was kept under.
_KEPT_AS: dict[Path, str] = {}

_SAVED_AFTER_RECOVERY: set[Path] = set()

#: For each settings file that this run may not write, what the system said.
_NOT_TO_WRITE: dict[Path, str] = {}

#: The last raw object read or committed. Never save a view padded with defaults.
_LAST_SETTINGS: dict[Path, dict[str, Any]] = {}


@dataclass
class _Pending:
    changes: dict[str, Any] = dataclass_field(default_factory=dict)
    replace: bool = False
    # Until a failed replacement can be checked, only later edits are owed in both outcomes.
    if_reset_saved: tuple[bytes, dict[str, Any]] | None = None

    def add(self, changes: dict[str, Any]) -> None:
        self.changes = _deep_merge(self.changes, copy.deepcopy(changes), pending=True)
        if self.if_reset_saved is not None:
            expected, later = self.if_reset_saved
            self.if_reset_saved = expected, _deep_merge(later, copy.deepcopy(changes), pending=True)


_PENDING_EDITS: dict[Path, _Pending] = {}

# A later refusal to read the file does not undo a completed write.
_WRITTEN: set[Path] = set()


def _not_to_write(settings_file: Path, refused: OSError) -> None:
    """Note that the system refused the settings file, so nothing is written over it and what is
    set from now on is kept in memory until the app closes."""
    reason = refused.strerror or "File unavailable"
    _NOT_TO_WRITE[settings_file] = reason
    log.warning("settings.json could not be opened (%s). It is not written over, and what is "
                "set now holds until the app closes.", reason)


def _read_saved(settings_file: Path, *, record_refusal: bool = True) -> Any:
    """The saved settings, None if absent, or a marker for unreadable or refused files."""
    try:
        with open(settings_file, "r", encoding="utf-8") as fh:
            saved = json.load(fh)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if record_refusal and settings_file not in _NOT_TO_WRITE:
            _not_to_write(settings_file, exc)
        return _REFUSED
    except ValueError:
        return _UNREADABLE
    return saved if isinstance(saved, dict) else _UNREADABLE


def saved_serial_port() -> str | None:
    """Read the preferred port without starting settings recovery. None means unconfirmed."""
    with _WRITE_LOCK:
        if not last_change_written():
            return None
        saved = _read_saved(paths.file("settings"), record_refusal=False)
        if saved is _UNREADABLE or saved is _REFUSED:
            return None
        port = _deep_merge(DEFAULTS, saved or {})["serial"]["default_port"]
        return port if isinstance(port, str) else None


def _set_aside() -> bool:
    """Move the unreadable settings file to ``settings.unreadable-<time>.json`` beside it, under a
    name no file has, and keep it to the person's account. Called with the write lock held."""
    settings_file = paths.file("settings")
    stamp = time.strftime("%Y%m%d_%H%M%S")
    kept, count = settings_file.with_name(f"settings.unreadable-{stamp}.json"), 1
    while kept.exists():
        count += 1
        kept = settings_file.with_name(f"settings.unreadable-{stamp}_{count}.json")
    try:
        os.rename(settings_file, kept)
    except FileNotFoundError:
        return True
    except OSError as exc:
        if settings_file not in _NOT_TO_WRITE:
            _not_to_write(settings_file, exc)
        return False
    try:
        os.chmod(kept, stat.S_IRUSR | stat.S_IWUSR)
    except OSError as exc:
        log.debug("chmod 0600 on the kept settings failed: %s", exc)
    owner_only(kept)
    _KEPT_AS[settings_file] = kept.name
    _SAVED_AFTER_RECOVERY.discard(settings_file)
    log.warning("settings.json could not be read. It was kept as %s, and the defaults are in use.",
                kept.name)
    return True


@dataclass(frozen=True)
class Reading:
    values: dict[str, Any]
    saved: frozenset[str]
    rejected: frozenset[str]
    older: bool
    digests: dict[str, bytes] = dataclass_field(default_factory=dict, repr=False)


def _digest(value: Any) -> bytes:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).digest()


def _with_edits(settings_file: Path, *, preserve_saved: bool = False) -> dict[str, Any]:
    raw = settled(_LAST_SETTINGS.get(settings_file, {}))
    if settings_file not in _PENDING_EDITS:
        return raw
    edits = _PENDING_EDITS[settings_file]
    return _deep_merge({} if edits.replace and not preserve_saved else raw, edits.changes)


def _reading(settings_file: Path) -> Reading:
    raw = _with_edits(settings_file)
    values = _deep_merge(DEFAULTS, copy.deepcopy(raw))
    saved = set()
    digests = {}
    refused = settings_file in _NOT_TO_WRITE
    known = _PENDING_EDITS.get(settings_file, _Pending()).changes if refused else raw
    for row in SETTINGS:
        fields = raw.get(row.section, {}) if row.section else raw
        if not isinstance(fields, dict):
            if row.section in known:
                saved.add(row.section)
            if row.section not in digests:
                digests[row.section] = _digest(fields)
            continue
        if row.key not in fields:
            continue
        edits = known.get(row.section, {}) if row.section else known
        if row.key in edits:
            saved.add(row.name)
        target = values[row.section] if row.section else values
        try:
            target[row.key] = row.parse(target[row.key])
        except (ValueError, OverflowError):
            digests[row.name] = _digest(fields[row.key])
            defaults = DEFAULTS[row.section] if row.section else DEFAULTS
            target[row.key] = (True if row.name == "security.secure_container"
                               else copy.deepcopy(defaults[row.key]))
        if refused and row.section == "safety" and row.key not in edits:
            # A remembered choice cannot be confirmed now, so it must not silence a warning.
            target[row.key] = DEFAULTS["safety"][row.key]
    rejected = frozenset(digests)
    if refused and settings_file not in _LAST_SETTINGS:
        values = UnconfirmedSettings(values)
    elif rejected:
        values = SettingsView(values)
    if isinstance(values, SettingsView):
        values.rejected = rejected
    return Reading(values, frozenset(saved), rejected,
                   older(_LAST_SETTINGS.get(settings_file, {})), digests)


def read_settings() -> Reading:
    """Recover damaged files once. Never write defaults back over an unreadable file."""
    settings_file = paths.file("settings")
    with _WRITE_LOCK:
        saved = _read_saved(settings_file)
        if saved is _REFUSED and settings_file not in _LAST_SETTINGS:
            # Release even a caller's recursive acquisition while waiting for the file.
            threading.Condition(_WRITE_LOCK).wait(timeout=0.25)
            saved = _read_saved(settings_file)
        if saved is _UNREADABLE:
            # A program outside this lock may have replaced the file since the first read.
            saved = _read_saved(settings_file)
            if saved is _UNREADABLE:
                saved = None if _set_aside() else _REFUSED
        if saved is not _REFUSED:
            _NOT_TO_WRITE.pop(settings_file, None)
            edits = _PENDING_EDITS.get(settings_file)
            if edits and edits.if_reset_saved is not None:
                expected, later = edits.if_reset_saved
                edits.if_reset_saved = None
                if isinstance(saved, dict) and _digest(saved) == expected:
                    _remember_write(settings_file, saved)
                    if later:
                        _PENDING_EDITS[settings_file] = _Pending(later)
            _LAST_SETTINGS[settings_file] = saved or {}
        return _reading(settings_file)


def load_settings() -> dict[str, Any]:
    """Return an independent view. UnconfirmedSettings cannot be used to rebuild lists."""
    return read_settings().values


def rejected_words(rejected: frozenset[str] | None = None) -> str | None:
    """Only schema names may reach the warning, never user input."""
    if rejected is None:
        rejected = read_settings().rejected
    names = sorted(rejected - {"security.secure_container"})
    words = []
    if names:
        words.append("Some saved settings could not be used, so the usual value applies: "
                     + ", ".join(names) + ".")
    if "security.secure_container" in rejected:
        words.append("Encrypt saved macros could not be read. "
                     "New macros need the access gate until you choose.")
    return " ".join(words) or None


_UNSAVED = ("Some settings are still in memory. Save any setting before closing the app "
            "to keep those changes.")


def problem() -> str | None:
    """What a person is told while this run has set the settings file aside, or may not write
    it, else None."""
    settings_file = paths.file("settings")
    refused = _NOT_TO_WRITE.get(settings_file)
    if refused is not None:
        return ("Your settings could not be opened, so they are not written over. What you set "
                f"now holds until the app closes. The system said: {refused}.")
    if settings_file in _PENDING_EDITS:
        return _UNSAVED
    kept = _KEPT_AS.get(settings_file)
    if kept is None:
        return None
    if settings_file in _SAVED_AFTER_RECOVERY:
        return (f"Your settings could not be read. They were kept as {kept}, "
                "and a new settings file has since been saved. Review the current choices below.")
    return (f"Your settings could not be read. They were kept as {kept}, "
            "and the defaults are in use.")


def recovery_outcome() -> dict[str, str] | None:
    """Describe a damaged settings file without returning any saved values."""
    settings_file = paths.file("settings")
    with _WRITE_LOCK:
        if settings_file in _NOT_TO_WRITE:
            return {"state": "run_only", "message":
                    "The settings file could not be opened. Changes made here last only until this app closes."}
        if settings_file in _PENDING_EDITS:
            return {"state": "run_only", "message": _UNSAVED}
        if settings_file in _KEPT_AS:
            if settings_file in _SAVED_AFTER_RECOVERY:
                return {"state": "saved", "message":
                        "A new settings file was saved after the damaged file was kept. Review the choices below."}
            return {"state": "defaults", "message":
                    "The damaged settings file was kept. Defaults are shown below for review before saving."}
        return None


def last_change_written() -> bool:
    """Whether the last change of the settings was written to the settings file, and does not
    only hold until the app closes."""
    settings_file = paths.file("settings")
    return (settings_file not in _PENDING_EDITS
            and (settings_file not in _NOT_TO_WRITE or settings_file in _WRITTEN))


def save_settings(settings: dict[str, Any]) -> None:
    """Replace the file with these choices, without adding defaults. Create the
    directory if needed. Serialize writers in this process and replace the file
    atomically via a temporary file. Use patch_settings for read-modify-write.

    If the system refuses to open or release the file, keep changes in memory only until
    exit.
    """
    if isinstance(settings, UnconfirmedSettings):
        raise ValueError(settings.message)
    patch_settings(settings, reset=True)


class SettingsHeld(RuntimeError):
    """A refused file can hold an edit for this run, but cannot forget a saved choice."""


def patch_settings(changes: dict[str, Any], *, follow: Iterable[str] = (),
                   reset: bool = False) -> dict[str, Any]:
    """Change only the supplied members. Following a default removes its saved override."""
    if older(changes):
        # A caller passing an older snapshot must not mark new choices as frozen defaults.
        changes = {**changes, "serial": changes["serial"].copy()}
        del changes["serial"]["timeout"]
    following = []
    for name in follow:
        row = BY_NAME.get(name)
        if row is None:
            raise ValueError(f"Unknown setting: {name}")
        fields = changes.get(row.section, {}) if row.section else changes
        if not isinstance(fields, dict) or row.key in fields:
            raise ValueError(f"Cannot set and follow the same setting: {name}")
        following.append(row)

    settings_file = paths.file("settings")
    with _WRITE_LOCK:
        current = load_settings()
        if settings_file in _NOT_TO_WRITE and not isinstance(current, UnconfirmedSettings):
            load_settings()
        if settings_file in _NOT_TO_WRITE:
            if following:
                raise SettingsHeld("The settings file could not be opened. Try again.")
            edits = _Pending(replace=True) if reset else _PENDING_EDITS.get(settings_file, _Pending())
            edits.add(changes)
            _PENDING_EDITS[settings_file] = edits
        else:
            raw = {} if reset else _with_edits(settings_file)
            committed = _deep_merge(raw, changes, follow=following)
            _commit(settings_file, committed)
        return _reading(settings_file).values


def _remember_write(settings_file: Path, committed: dict[str, Any]) -> None:
    _WRITTEN.add(settings_file)
    if settings_file in _KEPT_AS:
        _SAVED_AFTER_RECOVERY.add(settings_file)
    _PENDING_EDITS.pop(settings_file, None)
    _LAST_SETTINGS[settings_file] = copy.deepcopy(committed)


def _commit(settings_file: Path, committed: dict[str, Any]) -> None:
    _save_settings_unlocked(settings_file, committed)
    _remember_write(settings_file, committed)


def patch_map_entry(section: str, field: str, key: str, value: Any, *, patch=patch_settings):
    """Patch one entry under the settings lock. Dict values update only the supplied fields."""
    return patch({section: {field: MapEdits({key: value})}})


class ResetFailed(OSError):
    """The saved object is unchanged after a failed write."""


RESET_HELD = "Cannot read the settings safely. Nothing was reset."
RESET_UNCERTAIN = "Reset could not be confirmed. Reload settings to check."


def _reset_rows(raw: dict[str, Any]) -> tuple[Setting, ...]:
    rows = []
    for row in SETTINGS:
        fields = raw.get(row.section, {}) if row.section else raw
        if not isinstance(fields, dict):
            raise SettingsHeld(RESET_HELD)
        if not row.keep_on_reset and row.key in fields:
            rows.append(row)
    return tuple(rows)


def _reset_input(path: Path) -> tuple[dict[str, Any], tuple[Setting, ...], bytes]:
    saved = _LAST_SETTINGS.get(path, {})
    if path in _PENDING_EDITS:
        # A pending edit could conceal a malformed section on disk or vice versa.
        _reset_rows(saved)
        _reset_rows(_PENDING_EDITS[path].changes)
    raw = _with_edits(path, preserve_saved=True)
    # A held edit can mask a newer key on disk. Bind the review to both versions.
    return raw, _reset_rows(raw), _digest((saved, raw))


def reset_state() -> bytes:
    """Compare reset reviews in memory, including rejected values and unknown members."""
    with _WRITE_LOCK:
        load_settings()
        path = paths.file("settings")
        if path in _NOT_TO_WRITE:
            raise SettingsHeld(RESET_HELD)
        _, _, state = _reset_input(path)
        return state


def _hold_reset(path: Path, rows: tuple[Setting, ...]) -> None:
    # The first successful read replaces this view. Never queue its removals for a later save.
    if path in _LAST_SETTINGS:
        _LAST_SETTINGS[path] = _deep_merge(settled(_LAST_SETTINGS[path]), {}, follow=rows)
    if path in _PENDING_EDITS:
        edits = _PENDING_EDITS.pop(path)
        kept = _deep_merge(edits.changes, {}, follow=rows)
        if kept:
            _PENDING_EDITS[path] = _Pending(kept)
    _WRITTEN.discard(path)


def _commit_reset(path: Path, committed: dict[str, Any]) -> None:
    before = _LAST_SETTINGS[path]
    if _digest(committed) == _digest(before):
        _PENDING_EDITS.pop(path, None)
        return
    try:
        _commit(path, committed)
    except Exception as exc:
        log.error("Settings reset write raised %s", type(exc).__name__)
        # Replacement may have completed. In that case pending edits must not replay.
        after = _read_saved(path, record_refusal=False)
        if isinstance(after, dict):
            if _digest(after) == _digest(before):
                raise ResetFailed() from None
            if _digest(after) == _digest(committed):
                _remember_write(path, committed)
        elif after is _REFUSED and path in _PENDING_EDITS:
            _PENDING_EDITS[path].if_reset_saved = _digest(committed), {}
        raise


def reset_settings(
    *, check: Callable[[bytes], None] | None = None,
) -> tuple[dict[str, Any], list[str], int]:
    """Check and remove only ordinary choices from one locked snapshot."""
    with _WRITE_LOCK:
        current = load_settings()
        path = paths.file("settings")
        raw, rows, state = _reset_input(path)
        if path in _NOT_TO_WRITE:
            if check is not None:
                raise SettingsHeld(RESET_HELD)
            _hold_reset(path, rows)
        else:
            if check is not None:
                check(state)
            if not rows and path not in _PENDING_EDITS and not older(_LAST_SETTINGS[path]):
                return current, [], 0
            _commit_reset(path, _deep_merge(raw, {}, follow=rows))
        names = sorted(row.name for row in rows)
        return _reading(path).values, names[:64], max(0, len(names) - 64)


def _save_settings_unlocked(settings_file: Path, settings: dict[str, Any]) -> None:
    # Windows needs an owner-only ACL because chmod cannot enforce these permissions.
    secure_dir(settings_file.parent)

    tmp_path = settings_file.with_suffix(".json.tmp")
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(settings, fh, indent=2)
            # os.replace can commit the rename before the data reaches disk. Flush first so
            # power loss cannot leave a zero-filled settings file and reset every preference.
            fh.flush()
            os.fsync(fh.fileno())
        # Restrict access on systems that honor POSIX permissions.
        try:
            os.chmod(tmp_path, stat.S_IRUSR | stat.S_IWUSR)
        except OSError as exc:
            log.debug("chmod 0600 on settings failed: %s", exc)
        os.replace(tmp_path, settings_file)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp_path)
        raise
    try:
        os.chmod(settings_file, stat.S_IRUSR | stat.S_IWUSR)
    except OSError as exc:
        log.debug("chmod 0600 on settings failed: %s", exc)
    owner_only(settings_file)
