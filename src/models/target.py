"""Wireless targets discovered during scans."""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum

_BLE_MAC = re.compile(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\Z")


def normalize_ble_address(mac: str) -> str:
    """Canonicalize an explicit six-octet address without interpreting names or opaque IDs."""
    return mac.lower() if type(mac) is str and _BLE_MAC.fullmatch(mac) else mac


def normalize_target_key(key: str) -> str:
    """Allow BLE address spelling variants to find the same typed pool identity."""
    if type(key) is str and key.startswith("ble:"):
        return "ble:" + normalize_ble_address(key[4:])
    return key


class TargetType(Enum):

    AP = "ap"
    CLIENT = "client"
    BLE = "ble"
    SUBGHZ = "subghz"
    NFC = "nfc"
    RFID = "rfid"  # 125 kHz tags use a different command from 13.56 MHz NFC.
    ALPR = "alpr"  # Flock-You ALPR detection is for display only.


@dataclass
class Target:
    """mac holds a UID for NFC and SubGHz. ssid holds the AP or client SSID or the BLE
    name. RSSI is in dBm and channel applies to Wi-Fi and BLE. device_source is the
    discovery port, updated on each BLE report.

    timestamp and last_seen are the first and latest observations in UTC. vendor comes
    from the OUI. extra holds arbitrary metadata.
    """

    mac: str
    target_type: TargetType
    ssid: str = ""
    rssi: int = 0
    channel: int = 0
    device_source: str = ""
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    last_seen: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    encryption: str = ""
    vendor: str = ""
    extra: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.target_type is TargetType.BLE:
            self.mac = normalize_ble_address(self.mac)

    @property
    def key(self) -> str:
        """Unique identity key for deduplication."""
        mac = normalize_ble_address(self.mac) if self.target_type is TargetType.BLE else self.mac
        return f"{self.target_type.value}:{mac}"

    @property
    def age_seconds(self) -> float:
        """Seconds since first seen."""
        return (datetime.now(timezone.utc) - self.timestamp).total_seconds()

    def update_seen(self, rssi: int | None = None, channel: int | None = None) -> None:
        self.last_seen = datetime.now(timezone.utc)
        if rssi is not None:
            self.rssi = rssi
        if channel is not None:
            self.channel = channel

    def to_dict(self) -> dict:
        return {
            "mac": normalize_ble_address(self.mac) if self.target_type is TargetType.BLE else self.mac,
            "target_type": self.target_type.value,
            "ssid": self.ssid,
            "rssi": self.rssi,
            "channel": self.channel,
            "device_source": self.device_source,
            "timestamp": self.timestamp.isoformat(),
            "last_seen": self.last_seen.isoformat(),
            "encryption": self.encryption,
            "vendor": self.vendor,
            "extra": copy.deepcopy(self.extra) if self.target_type is TargetType.BLE else self.extra,
        }

    @classmethod
    def from_dict(cls, data: dict) -> Target:
        data = dict(data)
        data["target_type"] = TargetType(data.get("target_type", "ap"))
        for key in ("timestamp", "last_seen"):
            if isinstance(data.get(key), str):
                data[key] = datetime.fromisoformat(data[key])
        return cls(**data)
