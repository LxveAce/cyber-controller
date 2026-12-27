"""Receiver hints from the existing device registry. Checking a reservation grants no access."""

import hashlib
import json
import logging
import re
from collections import Counter
from dataclasses import dataclass
from typing import Literal

from src.core.device_readiness import _firmware_identified
from src.core.port_arbitration import canonical_port

log = logging.getLogger(__name__)
Blocked = Literal["Ambiguous", "Reserved", "Reservation unknown"]
Usb = tuple[str, str, str]


@dataclass(frozen=True)
class Port:
    key: str
    port: str
    generation: int
    hint: Literal["dedicated", "bridge"] | None
    connected: bool
    blocked: Blocked | None
    usb: Usb | None
    canonical: str
    known: bool
    bridge: bool
    unique: bool

    @property
    def label(self):
        if not self.canonical:
            return "Invalid port"
        if "://" in self.port or "/by-id/" in self.port or (self.usb and self.usb[2] in self.port):
            return "Receiver " + self.key[:8]
        return self.port


def identity(port, generation):
    return hashlib.sha256(json.dumps([port, generation], sort_keys=True).encode()).hexdigest()


def reservation(manager, canonical):
    try:
        arbiter = getattr(manager, "port_arbiter", None)
        if arbiter is not None:
            reserved = arbiter.is_reserved(canonical)
            if isinstance(reserved, bool):
                return "Reserved" if reserved else None
    except Exception:
        log.exception("GPS reservation check failed")
    return "Reservation unknown"


def _canonical(port):
    try:
        return canonical_port(port) if len(port) <= 59 else ""
    except ValueError:
        return ""


def _usb(device):
    values = device.vid, device.pid, device.serial_number
    if all(value and value.strip() for value in values):
        return device.vid.casefold(), device.pid.casefold(), device.serial_number
    return None


def ports(manager) -> tuple[Port, ...]:
    devices = manager.list_devices()
    names = Counter(_canonical(d.port) for d in devices)
    identities = Counter(_usb(d) for d in devices)
    result = []
    for device in devices:
        port = device.port
        generation = manager.generation(port)
        canonical = _canonical(port)
        usb = _usb(device)
        known = _firmware_identified(device.firmware)
        description = device.description or ""
        bridge = bool(re.search(r"\bCP210[4X]\b", description, re.I))
        hint = None
        if re.search(r"\b(GPS|GNSS|NMEA)\b", description, re.I):
            hint = "dedicated"
        elif bridge and not known:
            hint = "bridge"
        blocked = ("Ambiguous" if not canonical or names[canonical] != 1
                   else reservation(manager, canonical))
        connected = device.connected
        if manager.get_device(port) is not device or manager.generation(port) != generation:
            blocked = "Ambiguous"
        result.append(Port(identity(port, generation), port, generation, hint, connected,
                           blocked, usb, canonical, known, bridge, bool(usb and identities[usb] == 1)))
    return tuple(sorted(result, key=lambda p: (p.canonical, p.port)))
