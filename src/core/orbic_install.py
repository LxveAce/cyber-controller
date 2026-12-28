"""The one review an Orbic install answers to, whichever page asks for it, and what the page may
repeat of the installer's output.

The installer is handed the hotspot's admin password, and the Orbic's address is also that of
many home routers. So a review is bound to the adapter, to this computer's address on it and to
the hardware address of the device that answers there."""

from __future__ import annotations

import html
import json
from base64 import b64encode
from dataclasses import dataclass
from hashlib import new, sha256
from typing import Any, Iterable, List, Optional
from urllib.parse import quote, quote_plus

from src.core import host_platform
from src.core.backends import adb_backend

DEFAULT = "192.168.1.1"
NOT_STARTED = "The installer did not start."


class Refused(Exception):
    """Why no install was started. *plan* is what is left to confirm."""

    def __init__(self, status: int, reason: str, plan: Optional[Plan] = None) -> None:
        super().__init__(reason)
        self.status, self.plan = status, plan


@dataclass(frozen=True)
class Plan:
    address: str
    networks: Optional[dict]
    network: str
    device: adb_backend.OrbicDevice
    ready: bool
    review: str
    digest: str

    def unchanged(self) -> bool:
        """Whether the password would still go where it was reviewed to go."""
        # In words, since the system lists the same adapters in any order.
        return (network_words(adb_backend.orbic_networks(self.address), self.address) == self.network
                and adb_backend.orbic_device(self.address) == self.device)


def one_line(value: Any, limit: int = 40) -> str:
    """Words from the device or an adapter, on one line and of a bounded length."""
    if not isinstance(value, str):
        return ""
    return " ".join("".join(char if char.isprintable() else " " for char in value).split())[:limit]


def network_words(found: Optional[dict], address: str = DEFAULT) -> str:
    subnet = address.rpartition(".")[0] + ".x"
    if found is None:
        return (f"Unknown. Other networks on {subnet} could not be checked, so this address "
                "may reach a different device.")
    usb = one_line(found["orbic_iface"], 80)
    others = sorted({one_line(name, 80) for name in found["other_ifaces"]})
    if len(others) > (0 if usb else 1):
        return (f"Conflict. {' and '.join(others)} also on {subnet}, so this address may reach a "
                "different device. Disconnect every other network on it.")
    if usb:
        return f"No conflict found. {usb} is on {subnet}."
    if others:
        return (f"No conflict found. {others[0]} is on {subnet}. Make sure it is the "
                "Orbic's own network.")
    return f"No adapter is on {subnet}. Connect to the Orbic over USB or Wi-Fi."


def plan(address: str = DEFAULT, username: str = "admin") -> Plan:
    networks, device = adb_backend.orbic_networks(address), adb_backend.orbic_device(address)
    if device is None:
        advice = ("This app cannot confirm a device on macOS. Use rayhunter's own installer there."
                  if host_platform.system() == "Darwin" else
                  "Connect to the Orbic over USB or Wi-Fi, then try again.")
        raise Refused(409, f"No device could be identified at {address}. {advice} {NOT_STARTED}")
    network = network_words(networks, address)
    ready = adb_backend.find_installer() is not None
    review = "\n".join((
        f"Orbic RC400L at {address}" + (", the default address." if address == DEFAULT else "."),
        network,
        f"The password goes out through {one_line(device.adapter, 80)}, from {device.source}, to the "
        f"device with the hardware address {device.mac}.",
        "Uses the installer already on this computer." if ready else
        "Downloads the official rayhunter installer to this computer and checks its SHA-256.",
        "Installs the rayhunter service on the hotspot, then restarts it. Its connections drop during "
        "the restart.",
        "The installer receives the admin password as a process argument. Other programs on this "
        "computer can read it while the installer runs."))
    bound = (address, username, tuple(device), ready, review)
    return Plan(address, networks, network, device, ready, review, sha256(repr(bound).encode()).hexdigest())


def _forms(password: str) -> set:
    raw = password.encode(errors="replace")
    forms = {password, quote(raw, safe=""), quote_plus(raw), json.dumps(password)[1:-1],
             repr(password)[1:-1], html.escape(password), raw.hex()}
    forms |= {new(name, raw, usedforsecurity=False).hexdigest() for name in ("md5", "sha1", "sha256")}
    # Base64 writes the same bytes three ways, by where they start in the text it encodes.
    for before in range(3):
        encoded = b64encode(bytes(before) + raw).decode().rstrip("=")
        forms.add(encoded[(before * 8 + 5) // 6:len(encoded) - bool((before + len(raw)) % 3)])
    return {form.casefold() for form in forms if form}


def without(lines: Iterable[str], password: str) -> List[str]:
    """The installer's lines, less each that holds the password as typed or encoded."""
    forms = _forms(password)
    return [line for line in lines if not any(form in line.casefold() for form in forms)]
