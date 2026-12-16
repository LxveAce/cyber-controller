"""Bridge detector serial events into the field alert gate."""

from __future__ import annotations

import time
from threading import Lock

from src.core.device_manager import Origin, SendRefused
from src.core.field.alert import Alert
from src.core.field.source import SourceRef
from src.protocols.dragon_detector import NAME, DragonDetectorProtocol

_CATEGORIES = {
    "Flock": "flock", "Body cameras (axon)": "axon", "Camera glasses": "glasses",
    "ALPR vendor": "alpr", "Camera vendor": "camera", "Ring": "ring",
    "Drone / Remote ID": "drone", "Acoustic sensors (raven)": "raven",
    "Serial module (skimmer)": "skimmer", "Flipper": "hacker", "Pineapple": "hacker",
    "Pwnagotchi": "hacker", "Nyanbox": "hacker", "HaleHound": "hacker",
    "Biscuit": "hacker", "Dragon fox": "hacker", "BLE advert burst (hacker)": "hacker",
    "Find My / DULT (airtag)": "airtag", "SmartTag": "samsung_tag",
    "Google Find Hub": "google_tag", "Tile": "tile", "iBeacon": "ibeacon",
    "Disconnect burst (deauth)": "deauth", "SSID conflict (eviltwin)": "eviltwin",
    "WATCH LIST HIT": "mine",
}
_INCIDENTS = {"Disconnect burst (deauth)": "deauth", "SSID conflict (eviltwin)": "eviltwin"}
_EVIDENCE_GRADES = {
    "Body camera payload marker": "high",
    "Axon Bluetooth identifier": "high",
    "Flock accessory service": "high",
    "Camera maker Bluetooth identifier": "high",
    "Samsung SmartTag service": "high",
    "Google Find Hub frame": "high",
    "Tile service identifier": "high",
    "Apple Find My away frame": "high",
    "Flipper service identifier": "high",
    "Pwnagotchi beacon marker": "high",
    "Pwnagotchi frame signature": "high",
    "Decoded Remote ID broadcast": "high",
    "Flock Camera network name": "medium",
    "Remote ID service payload": "medium",
    "Meta maker and service identifiers": "medium",
    "Snap maker and service identifiers": "medium",
    "Biscuit service and name": "medium",
    "Apple unpaired tracker frame": "medium",
    "Find My or tracker service": "medium",
    "Remote ID vendor frame": "medium",
    "Drone frame reported": "medium",
    "Flock-style advertised name": "low",
    "Bodyworn advertised name": "low",
    "Axon hotspot name pattern": "low",
    "Xuntong battery identifier": "low",
    "Raven service identifiers": "low",
    "Apple iBeacon format": "low",
    "Apple Find My near-owner frame": "low",
    "Generic serial module name": "low",
    "Serial port service": "low",
    "Dragon fox test beacon": "low",
}


def _grade(title: str, evidence: str) -> str:
    if title == "WATCH LIST HIT":
        return "high"
    if title in _INCIDENTS:
        return "medium"
    if title == "Dragon fox":
        return "low"
    words = evidence.casefold()
    for phrase, grade in _EVIDENCE_GRADES.items():
        if words.startswith(phrase.casefold()):
            return grade
    return "medium"


class DragonLink:
    def __init__(self, ingestor, device_manager, hub) -> None:
        self._ingestor = ingestor
        self._manager = device_manager
        self._hub = hub
        self._lock = Lock()
        self._queried: dict[str, object] = {}
        self._versions: dict[str, str] = {}
        self._alerts = 0
        self._unknown = 0
        self._sequence = 0
        self._closed = False
        self._connection_opened = self._on_connection_opened
        self._device_changed = self._on_device_changed
        self._device_disconnected = self._on_device_disconnected
        if ingestor is not None:
            ingestor.add_event_observer(self._on_event)
        if device_manager is not None:
            device_manager.on_connection_opened(self._connection_opened)
            device_manager.on_device_changed(self._device_changed)
            device_manager.on_device_disconnected(self._device_disconnected)

    def _on_connection_opened(self, port, conn) -> None:
        with self._lock:
            self._queried.pop(port, None)
            self._versions.pop(port, None)
        self._query(port)

    def _on_device_changed(self, device) -> None:
        if device is not None:
            self._query(device.port)

    def _on_device_disconnected(self, device) -> None:
        if device is not None:
            with self._lock:
                self._queried.pop(device.port, None)
                self._versions.pop(device.port, None)

    def _query(self, port: str) -> None:
        if self._manager is None:
            return
        device = self._manager.get_device(port)
        binding = self._manager.bind(port)
        if device is None or device.firmware != NAME or binding is None:
            return
        with self._lock:
            if self._closed or self._queried.get(port) is binding.conn:
                return
            self._queried[port] = binding.conn
        try:
            sent = self._manager.send_text(port, "badge info", origin=Origin.AUTOMATIC, bound=binding)
        except (ValueError, SendRefused):
            with self._lock:
                if self._queried.get(port) is binding.conn:
                    self._queried.pop(port, None)
            return
        if sent:
            self._hub.publish("status", {"source": "dragon", "port": port, "state": "connected"})
        else:
            with self._lock:
                if self._queried.get(port) is binding.conn:
                    self._queried.pop(port, None)

    def _on_event(self, event, port: str) -> None:
        parser_for = getattr(self._ingestor, "parser_for", None)
        parser = parser_for(port) if parser_for else None
        if not isinstance(parser, DragonDetectorProtocol):
            return
        self._query(port)
        if event.event_type == "dragon_info":
            with self._lock:
                self._versions[port] = event.data["version"][:64]
            return
        if event.event_type != "dragon_alert":
            return
        data = event.data
        title = data["title"]
        category = _CATEGORIES.get(title)
        if category is None:
            with self._lock:
                self._unknown += 1
            return
        now = time.time()
        with self._lock:
            self._sequence += 1
            sequence = self._sequence
            self._alerts += 1
        incident = _INCIDENTS.get(title, "")
        grade = _grade(title, data["evidence"])
        self._hub.publish("detector", Alert(
            id=f"dragon-{sequence}", time_utc=now, category=category, label=title[:64],
            confidence=grade, evidence=(data["evidence"][:160],), transport="dragon",
            key=f"{port}:{category}"[:64], name=data["name"][:64], vendor="",
            rssi_peak=data["rssi"], count=1, first_seen=now, last_seen=now,
            sources=(SourceRef(family="dragon", id=port[:64], via="", hops=None, air=False),),
            receiver=None, priority={"low": 1, "medium": 2, "high": 3}[grade],
            state="new", incident=incident, session_id=None,
        ))

    def status(self) -> dict:
        with self._lock:
            return {"alerts": self._alerts, "unknown": self._unknown,
                    "versions": dict(self._versions), "queried": len(self._queried)}

    def cancel_all(self) -> None:
        """Nothing to stop: the link runs no work of its own. It reads what a detector says and
        asks a newly connected one for its version. STOP ALL stops the detector itself, and the
        link stays open for the next board; only ``close`` ends it."""

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        if self._ingestor is not None:
            self._ingestor.remove_event_observer(self._on_event)
        if self._manager is not None:
            self._manager.remove_connection_opened_callback(self._connection_opened)
            self._manager.remove_device_changed_callback(self._device_changed)
            self._manager.remove_device_disconnected_callback(self._device_disconnected)


def build(ctx) -> DragonLink:
    return DragonLink(ctx.ingestor, ctx.device_manager, ctx.hub)
