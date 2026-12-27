"""Select disabled, memory or eligible persistent BLE history from a settings snapshot.
A persistent choice still requires directory admission, a running journal with an owner
and live handling of security transitions. It promises neither availability nor
durability.

Read only the supplied mapping and retain no reference to it. No settings load,
environment lookup, home or config resolution, secure_store call, journal startup,
filesystem, process or network access. Check override syntax only. Keep a valid override
private. Never serialize HTTP status here or echo paths, raw settings, arbitrary modes
or exceptions in reasons.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any, Mapping, Optional

from src.config.settings_schema import rejected_in

MODE_DISABLED = "disabled"
MODE_MEMORY = "memory"
MODE_PERSISTENT = "persistent"
_KNOWN_MODES = (MODE_DISABLED, MODE_MEMORY, MODE_PERSISTENT)

# Caller-supplied path-syntax flavors, so both platforms are testable without touching a real path.
FLAVOR_POSIX = "posix"
FLAVOR_WINDOWS = "windows"
_KNOWN_FLAVORS = (FLAVOR_POSIX, FLAVOR_WINDOWS)

# Finite reason constants. A reason never contains a path, raw settings, or exception text.
REASON_MALFORMED_SETTINGS = "malformed_settings"
REASON_MALFORMED_SECTION = "malformed_ble_history_section"
REASON_MALFORMED_MODE = "malformed_mode"
REASON_UNKNOWN_MODE = "unknown_mode"
REASON_MALFORMED_ACK = "malformed_plaintext_ack"
REASON_PERSISTENT_REQUIRES_ACK = "persistent_requires_plaintext_ack"
REASON_SECURE_CONTAINER_CONFLICT = "secure_container_conflict"
REASON_MALFORMED_SECURITY = "malformed_security_section"
REASON_MALFORMED_OVERRIDE = "malformed_override_path"
REASON_MALFORMED_FLAVOR = "malformed_path_flavor"


@dataclass(frozen=True)
class BleHistoryPolicy:
    """Frozen eligibility decision. ``requested`` holds a known mode or None for
    malformed or unknown input. ``selected`` holds the usable mode or None with a fixed
    refusal reason. Keep ``override_path`` verbatim and private only for eligible
    persistent requests with absolute path syntax. Never resolve, create, open or
    publish it here.
    """

    requested: Optional[str]
    selected: Optional[str]
    reason: Optional[str] = None
    override_path: Optional[str] = None

    @property
    def eligible(self) -> bool:
        """True when a usable policy was selected (``disabled`` / ``memory`` / ``persistent``)."""
        return self.selected is not None


def _is_exact_bool(value: Any) -> bool:
    """Reject truthy substitutes such as 1 or ``"true"``."""
    return value is True or value is False


def _is_absolute_path_syntax(value: str, flavor: str) -> bool:
    """Reject blank paths and embedded NUL. Use ``is_absolute()`` for the chosen
    PurePosixPath or PureWindowsPath. Windows accepts full drive, UNC and extended paths
    but rejects host-only UNC, drive-relative, root-relative and relative paths. Never
    normalize, resolve or touch the path on disk.
    """
    if "\x00" in value or not value.strip():
        return False
    if flavor == FLAVOR_POSIX:
        return PurePosixPath(value).is_absolute()
    return PureWindowsPath(value).is_absolute()


def decide_ble_history_policy(
    settings: Any,
    *,
    override: Any = None,
    path_flavor: str = FLAVOR_POSIX,
) -> BleHistoryPolicy:
    """Return a frozen :class:`BleHistoryPolicy`. Check *override* and its posix or
    windows *path_flavor* only for an eligible persistent request with an override.
    Malformed or refused input gives ``selected=None`` with a fixed ``reason``.
    """
    if not isinstance(settings, Mapping):
        return BleHistoryPolicy(requested=None, selected=None, reason=REASON_MALFORMED_SETTINGS)

    # Only a missing key defaults to disabled. An explicit null is a configuration error.
    if "ble_history" not in settings:
        return BleHistoryPolicy(requested=MODE_DISABLED, selected=MODE_DISABLED)
    section = settings["ble_history"]
    if not isinstance(section, Mapping):
        return BleHistoryPolicy(requested=None, selected=None, reason=REASON_MALFORMED_SECTION)

    if "mode" not in section:
        requested = MODE_DISABLED
    else:
        raw_mode = section["mode"]
        if type(raw_mode) is not str:
            return BleHistoryPolicy(requested=None, selected=None, reason=REASON_MALFORMED_MODE)
        if raw_mode not in _KNOWN_MODES:
            # Never echo the arbitrary supplied mode into the decision.
            return BleHistoryPolicy(requested=None, selected=None, reason=REASON_UNKNOWN_MODE)
        requested = raw_mode

    # An invalid plaintext_ack is a configuration error in every mode.
    if "plaintext_ack" in section and not _is_exact_bool(section.get("plaintext_ack")):
        return BleHistoryPolicy(requested=requested, selected=None, reason=REASON_MALFORMED_ACK)

    if requested in (MODE_DISABLED, MODE_MEMORY):
        # Memory mode ignores the directory override.
        return BleHistoryPolicy(requested=requested, selected=requested)

    if section.get("plaintext_ack") is not True:
        return BleHistoryPolicy(
            requested=requested, selected=None, reason=REASON_PERSISTENT_REQUIRES_ACK)

    # Read security.secure_container from the same snapshot. Only a bool counts, regardless of
    # whether the store is unlocked.
    security = settings.get("security", {})
    if not isinstance(security, Mapping) or rejected_in(settings, "security.secure_container"):
        return BleHistoryPolicy(
            requested=requested, selected=None, reason=REASON_MALFORMED_SECURITY)
    secure = security.get("secure_container", False)   # missing nested field uses the False default
    if secure is True:
        return BleHistoryPolicy(
            requested=requested, selected=None, reason=REASON_SECURE_CONTAINER_CONFLICT)
    if secure is not False:
        return BleHistoryPolicy(
            requested=requested, selected=None, reason=REASON_MALFORMED_SECURITY)

    if override is None:
        return BleHistoryPolicy(requested=requested, selected=MODE_PERSISTENT, override_path=None)
    # Check the exact type first so a custom equality method can't run during membership tests.
    if type(path_flavor) is not str or path_flavor not in _KNOWN_FLAVORS:
        return BleHistoryPolicy(requested=requested, selected=None, reason=REASON_MALFORMED_FLAVOR)
    if type(override) is not str or not _is_absolute_path_syntax(override, path_flavor):
        return BleHistoryPolicy(
            requested=requested, selected=None, reason=REASON_MALFORMED_OVERRIDE)
    return BleHistoryPolicy(requested=requested, selected=MODE_PERSISTENT, override_path=override)
