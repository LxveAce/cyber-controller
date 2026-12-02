"""Store settings in ~/.cyber-controller/settings.json. Merge each saved section over
DEFAULTS to fill missing keys and sections in older files. Use mode 0600 to keep local
paths and operational preferences private.
"""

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
from pathlib import Path
from typing import Any

from src.security.win_acl import restrict_to_current_user, secure_dir

log = logging.getLogger(__name__)



# Top-level flags such as _disclaimer_ack share this dict with the settings sections.
DEFAULTS: dict[str, Any] = {
    "serial": {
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
        # Keep this path in sync with firmware_vault._DEFAULT_VAULT_DIR.
        "dir": str(Path.home() / ".cyber-controller" / "firmware_vault"),
    },
    # Warnings let the user proceed. suppress_all_warnings disables them without changing which
    # commands are available.
    "safety": {
        "confirm_dangerous": True,       # show a confirm before a dangerous send
        "suppress_all_warnings": False,  # master off-switch for per-command warnings
        # Probe a board as soon as it connects. Off: the probe types commands, and on a board
        # waiting at a Dead Man's Switch prompt those can count as failed password attempts.
        "identify_on_connect": False,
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
    # Wardrive uploads (WS-8). Opt-in, credential-gated per service; empty = that service isn't offered. The
    # Wardrive tab uploads its WigleWifi CSV to the chosen service when the token is set and the box has
    # internet (src/core/wardrive_upload.py). wigle_token = WiGLE "Encoded for use" (base64 apiName:apiToken
    # from the WiGLE account page); wdgwars_token = the 64-hex API key from wdgwars.pl ▸ Profile.
    "uploads": {
        "wigle_token": "",
        "wdgwars_token": "",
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

SETTINGS_DIR = Path.home() / ".cyber-controller"
SETTINGS_PATH = SETTINGS_DIR / "settings.json"

# Coordinates nested calls inside this process. Windows callers also share the named mutex below.
# A caller holding an old full snapshot still needs its own conflict handling.
_WRITE_LOCK = threading.RLock()


@contextlib.contextmanager
def _settings_lock():
    with _WRITE_LOCK:
        if os.name != "nt":
            yield
            return

        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.ReleaseMutex.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        path = os.path.normcase(os.path.abspath(SETTINGS_PATH))
        name = "Local\\CyberControllerSettings-" + hashlib.sha256(os.fsencode(path)).hexdigest()
        handle = kernel32.CreateMutexW(None, False, name)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            result = kernel32.WaitForSingleObject(handle, 0xFFFFFFFF)
            if result not in (0, 0x80):
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                yield
            finally:
                kernel32.ReleaseMutex(handle)
        finally:
            kernel32.CloseHandle(handle)



def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Return a new dict with override applied one level deep. Missing section keys keep
    their defaults. Preserve unknown top-level keys for forward compatibility.
    """
    merged: dict[str, Any] = {}
    for key, base_val in base.items():
        over_val = override.get(key)
        if isinstance(base_val, dict):
            # Ignore malformed sections such as a null serial setting. Callers expect a
            # dictionary.
            merged[key] = {**base_val, **over_val} if isinstance(over_val, dict) else dict(base_val)
        elif key in override:
            merged[key] = over_val
        else:
            merged[key] = base_val
    for key, over_val in override.items():
        if key not in merged:
            merged[key] = over_val
    return merged


def _defaults_copy() -> dict[str, Any]:
    """Return a deep-ish copy of DEFAULTS (sections copied so callers can mutate)."""
    return {k: dict(v) if isinstance(v, dict) else v for k, v in DEFAULTS.items()}


#: What ``_read_saved`` gives for a file that is not a JSON object.
_UNREADABLE = object()

#: For each settings file that this run set aside, the name it was kept under.
_KEPT_AS: dict[Path, str] = {}

#: For each settings file that this run may not write, what the system said.
_NOT_TO_WRITE: dict[Path, str] = {}

#: For each of those files, the settings that were set this run. They live in memory only.
_SET_THIS_RUN: dict[Path, dict[str, Any]] = {}


def _not_to_write(refused: OSError) -> None:
    """Note that the system refused the settings file, so nothing is written over it and what is
    set from now on is kept in memory until the app closes."""
    _NOT_TO_WRITE[SETTINGS_PATH] = refused.strerror or str(refused)
    log.warning("settings.json could not be opened (%s). It is not written over, and what is "
                "set now holds until the app closes.", refused)


def _read_saved() -> Any:
    """The saved settings: a dict, None when there is no file to use, or ``_UNREADABLE`` for a
    file that is not a JSON object."""
    try:
        with open(SETTINGS_PATH, "r", encoding="utf-8") as fh:
            saved = json.load(fh)
    except FileNotFoundError:
        return None
    except OSError as exc:
        _not_to_write(exc)
        return None
    except ValueError:
        return _UNREADABLE
    return saved if isinstance(saved, dict) else _UNREADABLE


def _set_aside() -> None:
    """Move the unreadable settings file to ``settings.unreadable-<time>.json`` beside it, under a
    name no file has, and keep it to the person's account. Called with the write lock held."""
    stamp = time.strftime("%Y%m%d_%H%M%S")
    kept, count = SETTINGS_PATH.with_name(f"settings.unreadable-{stamp}.json"), 1
    while kept.exists():
        count += 1
        kept = SETTINGS_PATH.with_name(f"settings.unreadable-{stamp}_{count}.json")
    try:
        os.rename(SETTINGS_PATH, kept)
    except OSError as exc:
        _not_to_write(exc)
        return
    try:
        os.chmod(kept, stat.S_IRUSR | stat.S_IWUSR)
    except OSError as exc:
        log.debug("chmod 0600 on the kept settings failed: %s", exc)
    restrict_to_current_user(kept)
    _KEPT_AS[SETTINGS_PATH] = kept.name
    log.warning("settings.json could not be read. It was kept as %s, and the defaults are in use.",
                kept.name)



def load_settings() -> dict[str, Any]:
    """Load settings from disk, deep-merged onto :data:`DEFAULTS`.

    Returns a complete settings dict even if the file is absent or partial. A file that is not
    a JSON object is moved to ``settings.unreadable-<time>.json`` beside it, so the next save
    cannot write over it, and the defaults are used.
    """
    with _settings_lock():
        if SETTINGS_PATH in _NOT_TO_WRITE:
            return _deep_merge(DEFAULTS, copy.deepcopy(_SET_THIS_RUN.get(SETTINGS_PATH, {})))
        saved = _read_saved()
        if saved is _UNREADABLE:
            # A program outside this lock may have replaced the file since the first read.
            saved = _read_saved()
            if saved is _UNREADABLE:
                _set_aside()
        if saved is None or saved is _UNREADABLE:
            return _defaults_copy()
        return _deep_merge(DEFAULTS, saved)


def problem() -> str | None:
    """What a person is told while this run has set the settings file aside, or may not write
    it, else None."""
    refused = _NOT_TO_WRITE.get(SETTINGS_PATH)
    if refused is not None:
        return ("Your settings could not be opened, so they are not written over. What you set "
                f"now holds until the app closes. The system said: {refused}.")
    kept = _KEPT_AS.get(SETTINGS_PATH)
    if kept is None:
        return None
    return (f"Your settings could not be read. They were kept as {kept}, "
            "and the defaults are in use.")


def last_change_written() -> bool:
    """Whether the last change of the settings was written to the settings file, and does not
    only hold until the app closes."""
    return SETTINGS_PATH not in _NOT_TO_WRITE


def save_settings(settings: dict[str, Any]) -> None:
    """Merge settings over DEFAULTS and write complete JSON with mode 0600. Create the
    directory if needed. Serialize writers in this process and replace the file
    atomically via a temporary file. Use patch_settings for read-modify-write.

    The settings are deep-merged onto :data:`DEFAULTS` before writing so the
    on-disk file is always complete.  The containing directory is created if
    needed. Written atomically via a temp file + replace, with this app's Windows
    processes serialized. For read-modify-write updates, use patch_settings. While the file is
    one the system would not open or let go of, nothing is written: the settings are kept in
    memory until the app closes.
    """
    with _settings_lock():
        load_settings()
        if SETTINGS_PATH in _NOT_TO_WRITE:
            _SET_THIS_RUN[SETTINGS_PATH] = copy.deepcopy(settings)
            return
        _save_settings_unlocked(settings)


def patch_settings(changes: dict[str, Any], *, reset: bool = False) -> dict[str, Any]:
    """Persist a section-key patch against the current settings and return it.

    Loading, merging and writing share the settings lock. Missing
    keys are preserved; explicit values, including null, replace their keys.
    With reset=True the patch starts from defaults, dropping saved extras.
    Separate load_settings/save_settings calls are not transactional. On Windows, this app's
    processes share one lock for reads and writes. Callers validate inputs before this call.
    """
    with _settings_lock():
        current = _defaults_copy() if reset else load_settings()
        committed = _deep_merge(current, changes)
        save_settings(committed)
        return committed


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
    restrict_to_current_user(SETTINGS_PATH)
