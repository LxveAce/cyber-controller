"""Look up firmware parsers by internal or display name. Each supported firmware has a
BaseProtocol subclass. For unknown or unspecified firmware, generic and raw pass every
non-empty line through as an info event without interpreting it.
"""

from __future__ import annotations

import importlib
import types

from src.protocols.base import BaseProtocol, CommandInfo, ParsedEvent
from src.protocols.bluejammer import BlueJammerProtocol
from src.protocols.bluestress import BlueStressProtocol
from src.protocols.bruce import BruceProtocol
from src.protocols.bw16 import BW16Protocol
from src.protocols.csi_sensor import CsiSensorProtocol
from src.protocols.dragon_detector import DragonDetectorProtocol
from src.protocols.drone_mesh import DroneMeshProtocol
from src.protocols.esp32_div import Esp32DivProtocol
from src.protocols.esp32_div_serial import Esp32DivSerialProtocol
from src.protocols.esp_at import EspAtProtocol
from src.protocols.flipper import FlipperProtocol
from src.protocols.flock_you import FlockYouProtocol
from src.protocols.ghost_esp import GhostESPProtocol
from src.protocols.halehound import HaleHoundProtocol
from src.protocols.lxvenode import LxveNodeProtocol
from src.protocols.lxveos import LxveOSProtocol
from src.protocols.marauder import MarauderProtocol
from src.protocols.meshtastic import MeshtasticProtocol
from src.protocols.nrf_bluenullifier import NrfBlueNullifier2Protocol
from src.protocols.quartermaster_node import QuartermasterNodeProtocol


class GenericProtocol(BaseProtocol):
    """Passthrough fallback protocol.

    Performs no firmware-specific parsing: every non-empty line is surfaced
    as an 'info' event with its raw text. Used when the firmware is unknown
    or when the caller explicitly wants raw serial output.
    """

    @property
    def protocol_name(self) -> str:
        return "generic"

    def parse_line(self, line: str) -> ParsedEvent | None:
        line = line.strip()
        if not line:
            return None
        return ParsedEvent(event_type="info", data={"message": line}, raw=line)

    def get_commands(self) -> list[CommandInfo]:
        return []

    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        if args:
            arg_str = " ".join(str(v) for v in args.values())
            return f"{cmd} {arg_str}"
        return cmd

    def identify(self, line: str) -> bool:
        # The generic protocol never claims a line during auto-detection;
        # it is only used as an explicit fallback.
        return False


PROTOCOLS: dict[str, type[BaseProtocol]] = {
    "marauder": MarauderProtocol,
    "ghost-esp": GhostESPProtocol,
    "bruce": BruceProtocol,
    "flipper": FlipperProtocol,
    "halehound": HaleHoundProtocol,
    "lxveos": LxveOSProtocol,
    "lxvenode": LxveNodeProtocol,
    "meshtastic": MeshtasticProtocol,
    "esp32-div": Esp32DivProtocol,
    "esp32-div-serial": Esp32DivSerialProtocol,
    "bw16": BW16Protocol,
    "bluejammer": BlueJammerProtocol,
    "nrf-bluenullifier2": NrfBlueNullifier2Protocol,
    "bluestress": BlueStressProtocol,
    "flock-you": FlockYouProtocol,
    "drone-mesh": DroneMeshProtocol,
    "csi-sensor": CsiSensorProtocol,
    "esp_at": EspAtProtocol,
    "quartermaster-node": QuartermasterNodeProtocol,
    "dragon-detector": DragonDetectorProtocol,
    # Fallbacks (both names map to the same passthrough class).
    "generic": GenericProtocol,
    "raw": GenericProtocol,
}

PROTOCOL_DISPLAY_NAMES: dict[str, str] = {
    "marauder": "ESP32 Marauder",
    "ghost-esp": "Ghost ESP",
    "bruce": "Bruce",
    "flipper": "Flipper Zero",
    "halehound": "HaleHound",
    "lxveos": "LxveOS",
    # LxveNode can parse relay telemetry. Keep it out of the public count until the private
    # board ships with a flash profile.
    "meshtastic": "Meshtastic",
    "esp32-div": "ESP32-DIV",
    # The esp32-div-serial parser has no released firmware. Reserve the public name and the
    # stock variant's rename until the fork ships.
    "bw16": "BW16 (RTL8720DN)",
    "bluejammer": "BlueJammer-V2 (lab-only)",
    "nrf-bluenullifier2": "nRF BlueNullifier 2 (lab-only)",
    "bluestress": "BlueStress (lab-only)",
    "flock-you": "Flock-You (ALPR detector)",
    # drone-mesh has a parser and model only. csi-sensor compiles but still needs live capture
    # verification. Neither belongs in the public firmware count.
    "quartermaster-node": "Quartermaster Node",
    # NOTE: "dragon-detector" is registered in PROTOCOLS above and works via identify()/
    # get_protocol, but has no display name until it ships, so it stays out of the advertised
    # parser count. Same posture as csi-sensor.
    "esp_at": "ESP-AT (Espressif)",
    "generic": "Generic / Raw",
    "raw": "Generic / Raw",
}

# Reverse lookup: display string -> internal name (case-insensitive).
_DISPLAY_TO_NAME: dict[str, str] = {
    disp.lower(): name for name, disp in PROTOCOL_DISPLAY_NAMES.items()
}


def get_protocol(name: str) -> BaseProtocol:
    """Return a protocol instance for the given internal name.

    Unknown names fall back to the generic passthrough protocol. Lookup is
    case-insensitive and tolerant of underscores vs. hyphens (e.g. both
    'ghost_esp' and 'ghost-esp' resolve to GhostESP).
    """
    if not name:
        return GenericProtocol()
    key = name.strip().lower()
    cls = PROTOCOLS.get(key)
    if cls is None:
        # Normalise underscores to hyphens for convenience (ghost_esp).
        cls = PROTOCOLS.get(key.replace("_", "-"))
    if cls is None:
        # Detection can omit separators, as in ghostesp and esp32div. Compare both spellings
        # before falling back.
        squashed = key.replace("_", "").replace("-", "")
        cls = next((c for n, c in PROTOCOLS.items() if n.replace("-", "") == squashed), None)
    if cls is None:
        return GenericProtocol()
    return cls()


def get_protocol_by_display(display: str) -> BaseProtocol:
    """Return a protocol instance for the given display name.

    Unknown display names fall back to the generic passthrough protocol.
    Lookup is case-insensitive.
    """
    if not display:
        return GenericProtocol()
    name = _DISPLAY_TO_NAME.get(display.strip().lower())
    if name is None:
        return GenericProtocol()
    return get_protocol(name)


def resolve_protocol_name(name: str) -> str | None:
    """Return the registered name, ignoring case and separators. For example, ghost_esp
    and Ghost ESP resolve to ghost-esp. Return None for unknown names and generic or raw
    so callers can distinguish detection from get_protocol's fallback.
    """
    if not name:
        return None
    key = name.strip().lower()
    for candidate in (key, key.replace("_", "-")):
        cls = PROTOCOLS.get(candidate)
        if cls is not None and cls is not GenericProtocol:
            return candidate
    # Tolerate a missing/space separator: 'ghostesp' / 'Ghost ESP' vs the registry key 'ghost-esp'.
    squashed = key.replace("_", "").replace("-", "").replace(" ", "")
    for reg_name, cls in PROTOCOLS.items():
        if cls is not GenericProtocol and reg_name.replace("-", "") == squashed:
            return reg_name
    return None


def list_protocols() -> list[str]:
    """Return internal names."""
    return list(PROTOCOLS.keys())


def capabilities_for(name: str) -> "frozenset[str]":
    """Capability tokens for the network view, Broadcast and AutoRouter. Unknown
    firmware and firmware with no declarations return an empty set.
    """
    try:
        return frozenset(getattr(get_protocol(name), "capabilities", frozenset()))
    except Exception:  # noqa: BLE001
        return frozenset()


# Keep this list in sync with core.device_detect.NON_SERIAL_CLI_FIRMWARE. Devices controlled by
# BLE or a separate app must not default to a serial CLI.
_DETECTED_NO_CLI_DRIVER_TYPE = {
    "biscuit": "controlmap",   # Biscuit Pro/Ultra: BLE-app-driven, no USB serial CLI
}


def driver_type_for(name: str) -> str:
    """Return text-cli for line commands and unknown firmware. A stream like Meshtastic
    carries binary frames without a text channel. A controlmap device such as BlueJammer
    or the Biscuit uses its own controls and has no serial command channel.
    """
    override = _DETECTED_NO_CLI_DRIVER_TYPE.get(name)
    if override:
        return override
    try:
        return getattr(get_protocol(name), "driver_type", "text-cli") or "text-cli"
    except Exception:  # noqa: BLE001
        return "text-cli"


def line_ending_for(name: str) -> str:
    """Return CR for Flipper and LF by default, including unknown firmware. AutoRouter,
    Broadcast and execute_action must set the terminator on the connection before
    writing. The device tab sets only its active connection, and an inactive Flipper
    silently ignores LF.
    """
    try:
        return getattr(get_protocol(name), "line_ending", "\n") or "\n"
    except Exception:  # noqa: BLE001
        return "\n"


def holds_dtr_for(name: str) -> bool:
    """Whether the firmware *name* wants its port's DTR line held high (see
    ``BaseProtocol.holds_dtr``). False for an unknown name and for ``""``."""
    return get_protocol(name).holds_dtr


# Maps internal name -> dotted module path so get_protocol_module() can return
# the module object itself (not just a parser instance).
_NAME_TO_MODULE: dict[str, str] = {
    "marauder": "src.protocols.marauder",
    "ghost-esp": "src.protocols.ghost_esp",
    "bruce": "src.protocols.bruce",
    "flipper": "src.protocols.flipper",
    "halehound": "src.protocols.halehound",
    "lxveos": "src.protocols.lxveos",
    "lxvenode": "src.protocols.lxvenode",
    "meshtastic": "src.protocols.meshtastic",
    "esp32-div": "src.protocols.esp32_div",
    "bw16": "src.protocols.bw16",
    "bluejammer": "src.protocols.bluejammer",
    "nrf-bluenullifier2": "src.protocols.nrf_bluenullifier",
    "bluestress": "src.protocols.bluestress",
    "flock-you": "src.protocols.flock_you",
    "drone-mesh": "src.protocols.drone_mesh",
    "esp_at": "src.protocols.esp_at",
    "quartermaster-node": "src.protocols.quartermaster_node",
    "dragon-detector": "src.protocols.dragon_detector",
    "generic": "src.protocols",  # GenericProtocol lives in __init__
    "raw": "src.protocols",
}


def get_protocol_module(name: str) -> types.ModuleType | None:
    """Return the module for access to attributes such as TARGET_ACTIONS. Unknown names
    return None without a generic fallback.
    """
    if not name:
        return None
    key = name.strip().lower()
    mod_path = _NAME_TO_MODULE.get(key)
    if mod_path is None:
        mod_path = _NAME_TO_MODULE.get(key.replace("_", "-"))
    if mod_path is None:
        return None
    return importlib.import_module(mod_path)


__all__ = [
    "BaseProtocol",
    "CommandInfo",
    "ParsedEvent",
    "MarauderProtocol",
    "GhostESPProtocol",
    "BruceProtocol",
    "FlipperProtocol",
    "HaleHoundProtocol",
    "MeshtasticProtocol",
    "Esp32DivProtocol",
    "BW16Protocol",
    "BlueJammerProtocol",
    "BlueStressProtocol",
    "NrfBlueNullifier2Protocol",
    "FlockYouProtocol",
    "DroneMeshProtocol",
    "LxveOSProtocol",
    "LxveNodeProtocol",
    "EspAtProtocol",
    "QuartermasterNodeProtocol",
    "DragonDetectorProtocol",
    "GenericProtocol",
    "PROTOCOLS",
    "PROTOCOL_DISPLAY_NAMES",
    "get_protocol",
    "get_protocol_by_display",
    "resolve_protocol_name",
    "get_protocol_module",
    "list_protocols",
    "capabilities_for",
    "driver_type_for",
    "line_ending_for",
    "holds_dtr_for",
]
