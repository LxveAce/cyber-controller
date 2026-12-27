"""Store settings in ~/.cyber-controller/settings.json. Merge each saved section over
DEFAULTS to fill missing keys and sections in older files. Use mode 0600 to keep local
paths and operational preferences private.
"""

from __future__ import annotations

import contextlib
import copy
import json
import logging
import os
import stat
import threading
import time
from pathlib import Path
from typing import Any

from src.core.storage import paths
from src.security.win_acl import owner_only, secure_dir

log = logging.getLogger(__name__)



# Top-level flags such as _disclaimer_ack share this dict with the settings sections.
DEFAULTS: dict[str, Any] = {
    "serial": {
        "default_port": "",
        "default_baud": 115200,
        # Keep the on-disk field in sync with SerialConnection's default. The UI never sets it
        # and device_manager omits the timeout argument.
        "timeout": 1.0,
    },
    "flash": {
        # None keeps each profile's baud rate. Some loaders need a lower speed. An explicit
        # override applies to every flash and backup read.
        "flash_baud": None,
        "verify": True,
        "auto_backup": True,
        "mode": "dio",
    },
    "cross_comm": {
        "auto_share": True,
        "dedup_by_mac": True,
    },
    "vault": {
        "dir": str(paths.dir("firmware-vault")),
    },
    # Warnings let the user proceed. suppress_all_warnings disables them without changing which
    # commands are available.
    "safety": {
        "confirm_dangerous": True,       # show a confirm before a dangerous send
        "suppress_all_warnings": False,  # master off-switch for per-command warnings
        # Probe a board as soon as it connects. Off: the probe types commands, and on a board
        # waiting at a Dead Man's Switch prompt those can count as failed password attempts.
        "identify_on_connect": False,
        "connect_on_arrival": False,
    },
    # The optional secure store encrypts internal saves with the gate key. Locked gates leave
    # those saves unreadable. Exports such as WiGLE CSVs stay in plain text for sharing.
    "security": {
        "secure_container": False,
    },
    # Default to Pro so upgrades keep every control visible. Simple hides the advanced groups
    # chosen by each tab's set_ui_mode().
    "interface": {
        "mode": "pro",
        "theme": "dark",
        # Auto uses QTouchDevice and remains unverified on touch hardware. The manual override
        # forces touch sizing and stacking.
        "touch_mode": "auto",
    },
    # Suppression controls the prompt. Enabled startup checks still run, and manual checks
    # ignore enabled. A larger release gap than suppressed_at_behind allows a new prompt.
    # Offline errors have their own suppression flag.
    "updates": {
        "enabled": True,
        "suppressed": False,
        "suppressed_at_behind": 0,
        "dismissed_version": "",
        "offline_error_suppressed": False,
        "last_seen_latest": "",
        "last_check_iso": "",
    },
    "drive": {
        "row_policy": "representative",
        "ignore": [],
        "part_rows": 50000,
    },
    "gps": {
        "source": "auto",
        "gpsd_host": "127.0.0.1",
        "gpsd_port": 2947,
    },
    "hostradio": {
        "wifi": True,
        "ble": False,
        "deep_scan": False,
        "deep_scan_plan": "balanced",
        "deep_scan_adapter": "auto",
        "tshark_path": "",
    },
    "scanners": {
        "nodes": [],
        "country": "US",
        "bands": ["2.4", "5"],
        "ble": False,
    },
    "sdr": {
        "program_paths": {},
        "receivers": {},
        "gain": "auto",
    },
    "listen": {
        "freq_hz": 0,
        "mode": "fm",
        "squelch": 0,
        "volume": 0.6,
    },
    "aircraft": {
        "source": "auto",
        "json_dir": "",
        "max_range_km": 300,
    },
    "lora": {
        "country": "",
        "networks": [],
        "sending": False,
        "tx_dbm": 17,
        "alias_mt": "",
        "alias_mc": "",
        "mt_node_id": 0,
        "lorawan": False,
    },
    "alerts": {
        "enabled": True,
        "categories": [],
        "mute": [],
        "sounds": {},
        "placement": "bottom",
        "volume": "medium",
        "watch": [],
        "skip": [],
        "recon_display_min": "low",
        "recon_alert_min": "medium",
        "recon_categories": ["flock", "axon", "glasses", "skimmer", "raven", "airtag", "drone", "alpr", "camera", "samsung_tag", "google_tag", "tile", "ring", "hacker", "karr"],
    },
    "quartermaster": {
        "folder": "",
    },
    # WiGLE uses "Encoded for use" (base64 apiName:apiToken). WDG Wars uses the
    # 64-hex API key from the wdgwars.pl profile.
    "uploads": {
        "wigle_token": "",
        "wdgwars_token": "",
        "wardrift_key": "",
        "wardrift_reporter": "",
        "wardrift_sequence": 0,
        "auto_upload": False,
    },
    # The user's own RuView sensing server (src/integrations/ruview). An empty url means none is
    # set up. The token is the one the server was started with, if it wants one.
    "ruview": {
        "url": "",
        "token": "",
    },
    "_interface_mode_ack": False,
    # One-time legal/authorized-use disclaimer acknowledgement (top-level scalar,
    # round-trips through _deep_merge). Shown once regardless of suppress_all_warnings.
    "_disclaimer_ack": False,
}

SETTINGS_DIR = paths.root()
SETTINGS_PATH = SETTINGS_DIR / "settings.json"

# Coordinates reads and writes inside this process. Other processes and callers holding an old
# full snapshot still need their own conflict handling.
_WRITE_LOCK = threading.RLock()


class UnconfirmedSettings(dict[str, Any]):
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
                pending: bool = False) -> dict[str, Any]:
    """Return a new dict with override applied one level deep. Missing section keys keep
    their defaults. Preserve unknown top-level keys for forward compatibility.
    """
    merged = copy.deepcopy(base)
    for key, changes in override.items():
        section = merged.get(key)
        if not isinstance(changes, dict):
            # Ignore malformed sections such as a null serial setting.
            if not isinstance(section, dict):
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

#: The last view read or committed for each file, including any edits still held in memory.
_LAST_SETTINGS: dict[Path, dict[str, Any]] = {}

#: Edits made while a file was refused, and whether they replace its saved values.
_PENDING_EDITS: dict[Path, tuple[dict[str, Any], bool]] = {}

# A later refusal to read the file does not undo a completed write.
_WRITTEN: set[Path] = set()


def _not_to_write(refused: OSError) -> None:
    """Note that the system refused the settings file, so nothing is written over it and what is
    set from now on is kept in memory until the app closes."""
    _NOT_TO_WRITE[SETTINGS_PATH] = refused.strerror or str(refused)
    log.warning("settings.json could not be opened (%s). It is not written over, and what is "
                "set now holds until the app closes.", refused)


def _read_saved(*, record_refusal: bool = True) -> Any:
    """The saved settings, None if absent, or a marker for unreadable or refused files."""
    try:
        with open(SETTINGS_PATH, "r", encoding="utf-8") as fh:
            saved = json.load(fh)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if record_refusal and SETTINGS_PATH not in _NOT_TO_WRITE:
            _not_to_write(exc)
        return _REFUSED
    except ValueError:
        return _UNREADABLE
    return saved if isinstance(saved, dict) else _UNREADABLE


def saved_serial_port() -> str | None:
    """Read the preferred port without starting settings recovery. None means unconfirmed."""
    with _WRITE_LOCK:
        if not last_change_written():
            return None
        saved = _read_saved(record_refusal=False)
        if saved is _UNREADABLE or saved is _REFUSED:
            return None
        port = _deep_merge(DEFAULTS, saved or {})["serial"]["default_port"]
        return port if isinstance(port, str) else None


def _set_aside() -> bool:
    """Move the unreadable settings file to ``settings.unreadable-<time>.json`` beside it, under a
    name no file has, and keep it to the person's account. Called with the write lock held."""
    stamp = time.strftime("%Y%m%d_%H%M%S")
    kept, count = SETTINGS_PATH.with_name(f"settings.unreadable-{stamp}.json"), 1
    while kept.exists():
        count += 1
        kept = SETTINGS_PATH.with_name(f"settings.unreadable-{stamp}_{count}.json")
    try:
        os.rename(SETTINGS_PATH, kept)
    except FileNotFoundError:
        return True
    except OSError as exc:
        if SETTINGS_PATH not in _NOT_TO_WRITE:
            _not_to_write(exc)
        return False
    try:
        os.chmod(kept, stat.S_IRUSR | stat.S_IWUSR)
    except OSError as exc:
        log.debug("chmod 0600 on the kept settings failed: %s", exc)
    owner_only(kept)
    _KEPT_AS[SETTINGS_PATH] = kept.name
    _SAVED_AFTER_RECOVERY.discard(SETTINGS_PATH)
    log.warning("settings.json could not be read. It was kept as %s, and the defaults are in use.",
                kept.name)
    return True



def load_settings() -> dict[str, Any]:
    """Load settings from disk, deep-merged onto :data:`DEFAULTS`.

    Returns a complete settings dict even if the file is absent or partial. A file that is not
    a JSON object is moved to ``settings.unreadable-<time>.json`` beside it, so the next save
    cannot write over it, and the defaults are used. An UnconfirmedSettings result cannot
    be used to rebuild a list or map because its saved entries are still unknown.
    """
    with _WRITE_LOCK:
        saved = _read_saved()
        previous = _LAST_SETTINGS.get(SETTINGS_PATH)
        if saved is _REFUSED and (previous is None or isinstance(previous, UnconfirmedSettings)):
            # Release even a caller's recursive acquisition while waiting for the file.
            threading.Condition(_WRITE_LOCK).wait(timeout=0.25)
            saved = _read_saved()
        if saved is _UNREADABLE:
            # A program outside this lock may have replaced the file since the first read.
            saved = _read_saved()
            if saved is _UNREADABLE:
                saved = None if _set_aside() else _REFUSED
        if saved is _REFUSED:
            if SETTINGS_PATH in _LAST_SETTINGS:
                return copy.deepcopy(_LAST_SETTINGS[SETTINGS_PATH])
            return UnconfirmedSettings(_defaults_copy())
        _NOT_TO_WRITE.pop(SETTINGS_PATH, None)
        current = _defaults_copy() if saved is None else _deep_merge(DEFAULTS, saved)
        pending = _PENDING_EDITS.get(SETTINGS_PATH)
        if pending is not None:
            changes, reset = pending
            current = _deep_merge(_defaults_copy() if reset else current, copy.deepcopy(changes))
        _LAST_SETTINGS[SETTINGS_PATH] = copy.deepcopy(current)
        return current


_UNSAVED = ("Some settings are still in memory. Save any setting before closing the app "
            "to keep those changes.")


def problem() -> str | None:
    """What a person is told while this run has set the settings file aside, or may not write
    it, else None."""
    refused = _NOT_TO_WRITE.get(SETTINGS_PATH)
    if refused is not None:
        return ("Your settings could not be opened, so they are not written over. What you set "
                f"now holds until the app closes. The system said: {refused}.")
    if SETTINGS_PATH in _PENDING_EDITS:
        return _UNSAVED
    kept = _KEPT_AS.get(SETTINGS_PATH)
    if kept is None:
        return None
    if SETTINGS_PATH in _SAVED_AFTER_RECOVERY:
        return (f"Your settings could not be read. They were kept as {kept}, "
                "and a new settings file has since been saved. Review the current choices below.")
    return (f"Your settings could not be read. They were kept as {kept}, "
            "and the defaults are in use.")


def recovery_outcome() -> dict[str, str] | None:
    """Describe a damaged settings file without returning any saved values."""
    with _WRITE_LOCK:
        if SETTINGS_PATH in _NOT_TO_WRITE:
            return {"state": "run_only", "message":
                    "The settings file could not be opened. Changes made here last only until this app closes."}
        if SETTINGS_PATH in _PENDING_EDITS:
            return {"state": "run_only", "message": _UNSAVED}
        if SETTINGS_PATH in _KEPT_AS:
            if SETTINGS_PATH in _SAVED_AFTER_RECOVERY:
                return {"state": "saved", "message":
                        "A new settings file was saved after the damaged file was kept. Review the choices below."}
            return {"state": "defaults", "message":
                    "The damaged settings file was kept. Defaults are shown below for review before saving."}
        return None


def last_change_written() -> bool:
    """Whether the last change of the settings was written to the settings file, and does not
    only hold until the app closes."""
    return (SETTINGS_PATH not in _PENDING_EDITS
            and (SETTINGS_PATH not in _NOT_TO_WRITE or SETTINGS_PATH in _WRITTEN))


def save_settings(settings: dict[str, Any]) -> None:
    """Merge settings over DEFAULTS and write complete JSON with mode 0600. Create the
    directory if needed. Serialize writers in this process and replace the file
    atomically via a temporary file. Use patch_settings for read-modify-write.

    If the system refuses to open or release the file, keep changes in memory only until
    exit.
    """
    if isinstance(settings, UnconfirmedSettings):
        raise ValueError(settings.message)
    patch_settings(settings, reset=True)


def patch_settings(changes: dict[str, Any], *, reset: bool = False) -> dict[str, Any]:
    """Apply a caller-validated section patch and return the result. Hold the settings
    lock across load, merge and write. Preserve omitted keys and accept explicit nulls.
    reset=True starts from defaults and drops saved extras. Separate load_settings and
    save_settings calls aren't transactional. The lock doesn't coordinate other
    processes.
    """
    with _WRITE_LOCK:
        current = load_settings()
        if SETTINGS_PATH in _NOT_TO_WRITE and not isinstance(current, UnconfirmedSettings):
            current = load_settings()
        committed = _deep_merge(DEFAULTS if reset else current, changes)
        if SETTINGS_PATH in _NOT_TO_WRITE:
            previous, previous_reset = _PENDING_EDITS.get(SETTINGS_PATH, ({}, False))
            held = _deep_merge({} if reset else previous, copy.deepcopy(changes), pending=True)
            _PENDING_EDITS[SETTINGS_PATH] = (held, reset or previous_reset)
        else:
            _save_settings_unlocked(committed)
            _WRITTEN.add(SETTINGS_PATH)
            if SETTINGS_PATH in _KEPT_AS:
                _SAVED_AFTER_RECOVERY.add(SETTINGS_PATH)
            _PENDING_EDITS.pop(SETTINGS_PATH, None)
        _LAST_SETTINGS[SETTINGS_PATH] = copy.deepcopy(committed)
        return dict(committed)


def patch_map_entry(section: str, field: str, key: str, value: Any, *, patch=patch_settings):
    """Patch one entry under the settings lock. Dict values update only the supplied fields."""
    return patch({section: {field: MapEdits({key: value})}})


def reset_settings() -> tuple[dict[str, Any], list[str], int]:
    """Reset from one locked snapshot and return changed field names, never their values."""
    with _WRITE_LOCK:
        before = load_settings()
        committed = patch_settings({"_disclaimer_ack": bool(before["_disclaimer_ack"])}, reset=True)
        names = []
        for section, old in before.items():
            new = committed.get(section)
            if isinstance(old, dict):
                if not old and section not in committed:
                    names.append(section)
                else:
                    for key, value in old.items():
                        if not isinstance(new, dict) or key not in new or value != new[key]:
                            names.append(f"{section}.{key}")
            elif section not in committed or old != new:
                names.append(section)
        names.sort()
        return committed, [name[:80] for name in names[:64]], max(0, len(names) - 64)


def _save_settings_unlocked(settings: dict[str, Any]) -> None:
    merged = _deep_merge(DEFAULTS, settings)
    # Windows needs an owner-only ACL because chmod cannot enforce these permissions.
    secure_dir(SETTINGS_DIR)

    tmp_path = SETTINGS_PATH.with_suffix(".json.tmp")
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(merged, fh, indent=2)
            # os.replace can commit the rename before the data reaches disk. Flush first so
            # power loss cannot leave a zero-filled settings file and reset every preference.
            fh.flush()
            os.fsync(fh.fileno())
        # Restrict access on systems that honor POSIX permissions.
        try:
            os.chmod(tmp_path, stat.S_IRUSR | stat.S_IWUSR)
        except OSError as exc:
            log.debug("chmod 0600 on settings failed: %s", exc)
        os.replace(tmp_path, SETTINGS_PATH)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp_path)
        raise
    try:
        os.chmod(SETTINGS_PATH, stat.S_IRUSR | stat.S_IWUSR)
    except OSError as exc:
        log.debug("chmod 0600 on settings failed: %s", exc)
    owner_only(SETTINGS_PATH)
