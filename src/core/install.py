"""Reconcile the portable executable with persistent state in ``~/.cyber-controller``.

Record the version on first use. Matching versions proceed unchanged. Silently migrate older
state, including pre-1.4 state without a version, then record the running version. Settings
deep-merge onto DEFAULTS and the AES-GCM vault versions its format independently. On
downgrade, continue with existing state and keep its marker. Keep invalid markers without
migration.

  * **fresh**    — no prior state → record the version, proceed.
  * **same**     — state from this version → proceed.
  * **upgrade**  — state from an older version → run any migrations, record the new version (silent;
                   settings deep-merge onto DEFAULTS and the AES-GCM vault carries its own format
                   version, so existing config stays usable).
  * **legacy**   — state exists but predates version tracking (pre-1.4) → treated as an upgrade.
  * **downgrade**— state from a newer version → retain its marker and continue against
                   existing state.
  * **unknown**  — an invalid version marker → retain it without migration.

Pure logic + filesystem only (no Qt) so it is unit-testable.
"""

from __future__ import annotations

import logging
import os
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from src.version import __version__, parse_recorded_version, parse_version

log = logging.getLogger(__name__)

# Overridable for tests.
_CONFIG_DIR = Path.home() / ".cyber-controller"

# Files that mark a *real* existing install (not just an empty/auto-created dir).
_STATE_MARKERS = (
    "settings.json", "access_gate.json", "vault.hdr.json", "vault.enc",
    "audit-trail.jsonl", "web_secret.key",
)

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


def captures_dir() -> Path:
    """The one canonical folder for Wi-Fi captures: ``$CC_CAPTURES_DIR`` or ``~/.cyber-controller/captures``.

    This unifies the capture->crack workflow around a single place: a raw ``.pcap``/``.pcapng`` retrieved
    from a device, the ``.hc22000`` an auto-EAPOL convert writes, and Crack Lab's Browse default all point
    here — so a just-captured file is one click from cracking (and one click from a WiGLE/WGD upload later).
    Created on first use; falls back to the path even if the mkdir fails (a picker just opens elsewhere)."""
    env = os.environ.get("CC_CAPTURES_DIR")
    d = Path(env) if env else (_CONFIG_DIR / "captures")
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        log.debug("could not create captures dir %s", d, exc_info=True)
    return d


def recon_dir() -> Path:
    """The folder for Recon scans: ``$CC_RECON_DIR`` or ``~/.cyber-controller/recon``.

    Every scan the Recon view runs or imports is kept under it until the user deletes it.
    Created on first use; falls back to the path even if the mkdir fails."""
    env = os.environ.get("CC_RECON_DIR")
    d = Path(env) if env else (_CONFIG_DIR / "recon")
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        log.debug("could not create recon dir %s", d, exc_info=True)
    return d


def _field_dir(variable: str, folder: str) -> Path:
    override = os.environ.get(variable)
    path = Path(override) if override else config_dir() / folder
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        log.debug("could not create field storage folder")
    return path


def drive_dir() -> Path:
    return _field_dir("CC_DRIVE_DIR", "drive")


def sdr_dir() -> Path:
    return _field_dir("CC_SDR_DIR", "sdr")


def aircraft_dir() -> Path:
    return _field_dir("CC_AIRCRAFT_DIR", "aircraft")


def alerts_dir() -> Path:
    return _field_dir("CC_ALERTS_DIR", "alerts")


def uploads_dir() -> Path:
    return _field_dir("CC_UPLOADS_DIR", "uploads")


def qm_import_dir() -> Path:
    return _field_dir("CC_QM_IMPORT_DIR", "qm-import")


def _version_file() -> Path:
    return _CONFIG_DIR / ".installed_version"


def has_existing_state() -> bool:
    d = _CONFIG_DIR
    if not d.is_dir():
        return False
    return any((d / m).exists() for m in _STATE_MARKERS)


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


def run_migrations(from_v: str | None, to_v: str = __version__) -> list[str]:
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
    return applied


def reconcile(current: str = __version__) -> str:
    """Return the startup classification for any UI or headless run. Migrate upgrades and record
    fresh, same, upgrade and legacy versions. Keep downgrade and unknown markers.
    """
    global _last_reconciliation
    prior = installed_version()
    status = classify(current, prior)
    if status in ("upgrade", "legacy"):
        run_migrations(prior, current)
        log.info("Cyber Controller config carried forward to v%s (was %s)", current, prior or "pre-1.4")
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
