"""Reconcile the portable executable with persistent state in ``~/.cyber-controller``.

Record the version on first use. Matching versions proceed unchanged. Silently migrate older
state, including pre-1.4 state without a version, then record the running version. Settings
deep-merge onto DEFAULTS and the AES-GCM vault versions its format independently. On
downgrade, continue with existing state and keep its marker. Keep invalid markers without
migration.

Track the versions of copies set aside when replacing a Windows single-file build. Only the
filesystem is needed, with no Qt dependency.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from src.core import log_files
from src.core.storage import paths
from src.version import __version__, parse_recorded_version, parse_version

log = logging.getLogger(__name__)

# Overridable for tests.
_CONFIG_DIR = paths.root()

# Files that mark a *real* existing install (not just an empty/auto-created dir).
_STATE_MARKERS = (
    "settings.json", "access_gate.json", "vault.hdr.json", "vault.enc",
    "audit-trail.jsonl", "web_secret.key",
)

_VERSION_NAME = ".installed_version"

_DIGEST = re.compile(r"[0-9a-f]{64}")

# Run a migration only when the upgrade crosses its boundary (from < boundary <= to).
_MIGRATIONS: list[tuple[str, object]] = []


@dataclass(frozen=True)
class VersionState:
    current: str
    recorded: str | None
    outcome: str

    @property
    def warning(self) -> str | None:
        if self.outcome == "downgrade":
            return (f"This is version {self.current}, but existing state was written by "
                    f"{self.recorded}. The newer record was kept while this older build continues "
                    "against existing state.")
        if self.outcome == "migration_failed":
            return "A configuration migration failed. The app will retry it on the next start."
        if self.outcome == "unknown":
            return (f"This is version {self.current}, but the installed version record "
                    f"{self.recorded!r} could not be read as a version. The record was kept and "
                    "no migration ran.")
        return None


_last_reconciliation: VersionState | None = None


def snapshot() -> VersionState:
    """The result of startup reconciliation, without allowing a caller to change it."""
    if _last_reconciliation is not None:
        return _last_reconciliation
    recorded = installed_version()
    return VersionState(__version__, recorded, classify(__version__, recorded))


def config_dir() -> Path:
    return _CONFIG_DIR


def _field_dir(place: str) -> Path:
    """The folder *place*, made on first use. A caller gets the path when it cannot be made, too."""
    path = paths.dir(place, root=config_dir())
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        log.debug("could not create the data folder %s", place, exc_info=True)
    return path


def captures_dir() -> Path:
    """The one folder for Wi-Fi captures, which the crack page and the uploads read from too."""
    return _field_dir("captures")


def recon_dir() -> Path:
    """The folder for Recon scans, which are kept until the user deletes them."""
    return _field_dir("recon")


def drive_dir() -> Path:
    return _field_dir("drive")


def sdr_dir() -> Path:
    return _field_dir("sdr")


def aircraft_dir() -> Path:
    return _field_dir("aircraft")


def alerts_dir() -> Path:
    return _field_dir("alerts")


def uploads_dir() -> Path:
    return _field_dir("uploads")


def qm_import_dir() -> Path:
    return _field_dir("qm-import")


def _version_file() -> Path:
    return _CONFIG_DIR / _VERSION_NAME


def has_existing_state() -> bool:
    d = _CONFIG_DIR
    if not d.is_dir():
        return False
    return any((d / m).exists() for m in _STATE_MARKERS)


def _is_the_apps(folder: Path) -> bool:
    """Whether *folder* holds a file that only this app makes.

    The version is noted at every start. The log is there before it, and in a copy that was made
    without hidden files. No other name of the app's is proof: ``settings.json`` or ``captures``
    can be another program's, and the app would read and write over them.
    """
    marks = (folder / _VERSION_NAME, paths.dir("logs", root=folder) / log_files.NAME)
    return any(mark.is_file() and not mark.is_symlink() for mark in marks)


def _why_not_new(folder: Path) -> str:
    """Why *folder*, which cannot be listed, cannot be made either; "" when it can be. The nearest
    part of its path that is there has to be a folder."""
    for part in (folder, *folder.parents):
        if os.path.lexists(part):
            if os.path.isdir(part):
                return ""
            return f"\"{part}\" is {'a file' if os.path.isfile(part) else 'not a folder'}"
    return f"there is no \"{folder.anchor}\""


def refuse_other_files(folder: Path) -> None:
    """Refuse the *folder* a person chose for the app's data when it is in use for something else.
    A new or empty one is taken, and one with a file in it that only the app makes.

    A start closes the folder and all that lies in it to every other account.

    Raises:
        paths.RootRefused: the folder holds other files, or can be neither read nor made.
    """
    way_on = ""
    try:
        names = sorted(os.listdir(folder))
        if not names or _is_the_apps(folder):
            return
        why = (f"where other files already lie, \"{names[0]}\" among them. The app would close them "
               "to every other account")
        way_on = (" If the folder is the app's own, from before version 1.4.0 or copied without its "
                  f"hidden files, put an empty file named \"{_VERSION_NAME}\" in it and start again.")
    except (FileNotFoundError, NotADirectoryError):
        reason = _why_not_new(folder)
        if not reason:
            return
        why = f"where no folder can be made: {reason}"
    except OSError as error:
        why = f"which cannot be read as a folder: {error.strerror or error}"
    raise paths.RootRefused(
        f"{paths.ROOT_VARIABLE} is set to \"{folder}\", {why}. Set it to the full path of a new or "
        f"empty folder, or clear it to use the folder in your home folder.{way_on}")


def installed_version() -> str | None:
    """The version that last wrote the config dir, or None if unrecorded (fresh or pre-1.4 'legacy')."""
    f = _version_file()
    try:
        if f.exists():
            return f.read_text(encoding="utf-8").strip() or None
    except Exception:
        log.debug("could not read installed-version marker", exc_info=True)
    return None


def record_version(v: str = __version__) -> None:
    try:
        _CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        _version_file().write_text(v, encoding="utf-8")
    except Exception:
        log.debug("could not record installed version", exc_info=True)


def _kept_copies_file() -> Path:
    return _CONFIG_DIR / ".kept_copies"


def kept_copies() -> dict[str, str]:
    """The copies of the program that were set aside before a swap, as SHA-256 to version: the
    newest first, and the one before it. Empty when none is recorded or the record cannot be
    read. An entry that is not a digest and a version is passed over."""
    try:
        held = json.loads(_kept_copies_file().read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    copies: dict[str, str] = {}
    for digest, version in (held.items() if isinstance(held, dict) else ()):
        if not (isinstance(version, str) and _DIGEST.fullmatch(digest)):
            continue
        try:
            parse_recorded_version(version)
        except ValueError:
            continue
        copies[digest] = version
    return copies


def kept_copy_version(sha256: str) -> str | None:
    """The version of the kept program whose SHA-256 is *sha256*, or None when the app has no
    record of it. The record names a copy by its bytes, never by where it lies."""
    return kept_copies().get(sha256)


def record_kept_copy(sha256: str, version: str = __version__) -> None:
    """Record that the copy of the program whose SHA-256 is *sha256* is *version*.

    The copy recorded before stays recorded with it: when the swap this copy was set aside for
    does not happen, the older copy is still the kept one, and is still named. Raises
    ``OSError`` when the record cannot be written, so a caller never keeps a copy it cannot
    name."""
    older = next((entry for entry in kept_copies().items() if entry[0] != sha256), None)
    record = {sha256: version, **({older[0]: older[1]} if older else {})}
    _CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    _kept_copies_file().write_text(json.dumps(record), encoding="utf-8")


def classify(current: str = __version__, stored: str | object = "__auto__") -> str:
    if stored == "__auto__":
        stored = installed_version()
    if stored is not None:
        try:
            recorded = parse_recorded_version(stored)  # type: ignore[arg-type]
        except ValueError:
            return "unknown"
    if not has_existing_state():
        return "fresh"
    if stored is None:
        return "legacy"
    try:
        running = parse_version(current)
    except ValueError:
        return "unknown"
    if running == recorded:
        return "same"
    return "upgrade" if running > recorded else "downgrade"


def backup_config_dir() -> Path | None:
    """Rename the config directory with a timestamp for a fresh start and return the backup
    path. Nothing is destroyed. Move it back to restore the installation.
    """
    d = _CONFIG_DIR
    if not d.is_dir():
        return None
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    bk = d.with_name(d.name + ".bak." + stamp)
    i = 1
    while bk.exists():
        bk = d.with_name(f"{d.name}.bak.{stamp}-{i}")
        i += 1
    try:
        shutil.move(str(d), str(bk))
        log.info("backed up existing config to %s", bk)
        return bk
    except Exception:
        log.exception("config backup failed")
        return None


def run_migrations(from_v: str | None, to_v: str = __version__, *,
                   failed: list[str] | None = None) -> list[str]:
    applied: list[str] = []
    prior = parse_recorded_version(from_v) if from_v else (0, 0, 0, 0, 0)
    current = parse_version(to_v)
    for ver, fn in _MIGRATIONS:
        if prior < parse_version(ver) <= current:
            try:
                fn()  # type: ignore[operator]
                applied.append(ver)
            except Exception:
                log.exception("migration %s failed", ver)
                if failed is not None:
                    failed.append(ver)
    return applied


def reconcile(current: str = __version__) -> str:
    """Return the startup classification for any UI or headless run. Migrate upgrades and record
    fresh, same, upgrade and legacy versions. Keep downgrade and unknown markers.
    """
    global _last_reconciliation
    prior = installed_version()
    status = classify(current, prior)
    if status in ("upgrade", "legacy"):
        failed = []
        run_migrations(prior, current, failed=failed)
        if failed:
            status = "migration_failed"
        else:
            log.info("Cyber Controller config carried forward to v%s (was %s)",
                     current, prior or "pre-1.4")
            record_version(current)
    elif status in ("fresh", "same"):
        record_version(current)
    elif status == "downgrade":
        log.warning(
            "Existing config was written by a newer version (v%s) than this build (v%s); "
            "the newer marker is kept while this build uses existing state.", prior, current,
        )
    _last_reconciliation = VersionState(current, prior, status)
    return status
