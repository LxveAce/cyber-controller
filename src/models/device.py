"""Connected hardware and its reported state."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class BoardType(Enum):

    ESP32 = "esp32"
    ESP32_S2 = "esp32-s2"
    ESP32_S3 = "esp32-s3"
    ESP32_C3 = "esp32-c3"
    ESP8266 = "esp8266"
    FLIPPER_ZERO = "flipper-zero"
    RASPBERRY_PI = "raspberry-pi"
    ANDROID_ADB = "android-adb"
    UNKNOWN = "unknown"


class Protocol(Enum):

    MARAUDER = "marauder"
    GHOST_ESP = "ghost-esp"
    BRUCE = "bruce"
    HALEHOUND = "halehound"
    MESHTASTIC = "meshtastic"
    FLIPPER = "flipper"
    GENERIC = "generic"
    UNKNOWN = "unknown"


@dataclass
class Device:
    """A device on a serial port. firmware holds the detected identifier and name is for
    display. USB vid and pid are hex strings. The serial number is optional.
    """

    port: str
    name: str = ""
    firmware: str = ""
    #: A manual firmware choice must survive automatic detection after a probe.
    firmware_forced: bool = False
    protocol: Protocol = Protocol.UNKNOWN
    connected: bool = False
    serial_number: str = ""
    board_type: BoardType = BoardType.UNKNOWN
    baud_rate: int = 115200
    vid: str = ""
    pid: str = ""
    description: str = ""
    tags: list[str] = field(default_factory=list)
    # An open serial link does not mean the firmware answered. The probe distinguishes silence
    # (no-reply) from an untested link (unknown) and a driver without a text CLI (no-cli).
    health: str = "unknown"
    fw_banner: str = ""  # an identifying line captured from the probe reply (best-effort)

    def __post_init__(self) -> None:
        if not self.name:
            self.name = f"Device@{self.port}"

    @property
    def display_name(self) -> str:
        status = "connected" if self.connected else "disconnected"
        fw = f" [{self.firmware}]" if self.firmware else ""
        return f"{self.name} ({self.port}){fw} — {status}"

    @property
    def capabilities(self) -> "frozenset[str]":
        """Capability tokens this node's firmware supports (wifi / ble / subghz / nfc / ir / gps / lora / …).
        A read-only view over the protocol capability map, so a connected device can be treated as a node with
        known abilities (network view + Broadcast/AutoRouter applicability). Empty for an unknown firmware or
        one that declares none. The firmware identifier is the lookup key; the protocol enum is the fallback."""
        from src.protocols import (
            capabilities_for,  # lazy: keep models independent of the protocols package
        )
        return capabilities_for(self.firmware or self.protocol.value)

    @property
    def driver_type(self) -> str:
        """Read-only driver type by firmware ID, falling back to the protocol enum. The
        default text-cli accepts line commands. A stream such as Meshtastic uses binary
        frames without a text channel. A controlmap such as BlueJammer's web UI has no
        serial command channel.
        """
        from src.protocols import (
            driver_type_for,  # lazy: keep models independent of the protocols package
        )
        return driver_type_for(self.firmware or self.protocol.value)

    def to_dict(self) -> dict:
        return {
            "port": self.port,
            "name": self.name,
            "firmware": self.firmware,
            "protocol": self.protocol.value,
            "connected": self.connected,
            "serial_number": self.serial_number,
            "board_type": self.board_type.value,
            "baud_rate": self.baud_rate,
            "vid": self.vid,
            "pid": self.pid,
            "description": self.description,
            "tags": self.tags,
            "health": self.health,
            "fw_banner": self.fw_banner,
        }

    @classmethod
    def from_dict(cls, data: dict) -> Device:
        data = dict(data)
        data["protocol"] = Protocol(data.get("protocol", "unknown"))
        data["board_type"] = BoardType(data.get("board_type", "unknown"))
        return cls(**data)
