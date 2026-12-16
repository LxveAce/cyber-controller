"""Forward parsed board sightings to the field hub."""

import time
from threading import RLock

from src.core.field.codec import identifier, sequence
from src.core.field.observation import Observation


class BoardsUnavailable(ValueError):
    """No requested reader is connected."""


def selected_ports(options):
    if not options:
        return None
    if options.keys() != {"ports"}:
        raise ValueError("Expected board ports.")
    ports = sequence(identifier, 64)(options["ports"])
    if not ports or len(set(ports)) != len(ports):
        raise ValueError("Choose one or more distinct boards.")
    return ports


def session_ports(session):
    return tuple(ref.id for ref in session.sources if ref.family == "board" and ref.via == "boards")


_KINDS = {
    "ap_found": "wifi",
    "client_found": "wifi",
    "ble_found": "ble",
    "ble_observation": "ble",
}


def _observation(kind, data, port, session_id):
    label = None
    if kind == "ap_found":
        address = data.get("bssid")
        name = "" if data.get("name_incomplete") else data.get("ssid")
    elif kind == "client_found":
        address = data.get("client_mac") or data.get("mac")
        name = ""
    else:
        address = data.get("mac") or data.get("addr") or data.get("address")
        label = (data.get("label") or "")[:64] or None
        name = data.get("name") or label

    now = time.time()
    address_type = data.get("address_type") or data.get("type")
    return Observation.from_json(dict(
        kind=_KINDS[kind], address=address,
        address_type=address_type if address_type in ("public", "random") else "",
        name=(name or "")[:64], name_hex=data.get("name_hex"), label=label,
        auth=data.get("encryption") or data.get("enc") or data.get("auth") or "",
        channel=data.get("channel") or None, frequency_mhz=data.get("frequency_mhz"),
        band=data.get("band") or "", rssi=data.get("rssi"), rssi_estimated=False,
        flags=data.get("flags"), mfgr_id=data.get("mfgr_id"), rcois=data.get("rcois") or "",
        heard_at=data.get("heard_at", now), received_at=now,
        source=dict(family="board", id=port, via="", hops=None, air=False),
        session_id=session_id, advertisement_hex=data.get("advertisement_hex"),
    ))


class BoardSource:
    def __init__(self, ingestor, hub, devices=None):
        self._ingestor = ingestor
        self._hub = hub
        self._devices = devices
        self._lock = RLock()
        self._observer = None
        self._session_id = None
        self._dropped = 0
        self._ports = None

    def connected(self):
        if self._devices is None or self._ingestor is None:
            return []
        ports = []
        parser_for = getattr(self._ingestor, "parser_for", None)
        for device in self._devices.list_connected():
            try:
                port = identifier(device.port)
            except ValueError:
                continue
            if parser_for:
                parser = parser_for(port)
                if parser is None or getattr(parser, "protocol_name", "") == "dragon-detector":
                    continue
            ports.append(port)
        return ports

    def status(self) -> dict:
        with self._lock:
            available = self._ingestor is not None
            return dict(ok=available, reason="" if available else "Board input unavailable.",
                        running=self._observer is not None, session_id=self._session_id,
                        dropped=self._dropped, ports=self._ports)

    def start(self, session_id: str | None, request: dict) -> dict:
        selected = selected_ports(request)

        def observe(event, port):
            if started is not None and port not in started:
                return
            kind = getattr(event, "event_type", "")
            data = getattr(event, "data", None)
            if kind not in _KINDS or not isinstance(data, dict) or "qm" in data:
                return
            parser_for = getattr(self._ingestor, "parser_for", None)
            parser = parser_for(port) if parser_for else None
            if "dragon-detector" in (getattr(parser, "protocol_name", None),
                                     getattr(event, "protocol_name", None),
                                     getattr(event, "protocol", None), data.get("protocol")):
                return
            with self._lock:
                if self._observer is not observe:
                    return
                try:
                    item = _observation(kind, data, port, session_id)
                except (ValueError, TypeError):
                    self._dropped += 1
                    return
            self._hub.publish("observation", item)

        with self._lock:
            if self._ingestor is not None and self._observer is None:
                started = None
                if selected is not None:
                    connected = set(self.connected())
                    started = tuple(port for port in selected if port in connected)
                    if not started:
                        return dict(ok=False, reason="None of the selected boards is available.")
                self._ingestor.add_event_observer(observe)
                self._observer = observe
                self._ports = started
                self._session_id = session_id
                self._dropped = 0
            return self.status()

    def stop(self) -> dict:
        with self._lock:
            if self._observer is not None:
                self._ingestor.remove_event_observer(self._observer)
                self._observer = None
                self._ports = None
                self._session_id = None
            return self.status()

    def running(self) -> bool:
        """Whether work is running now, for what STOP ALL says. Takes no lock."""
        return self._observer is not None

    def cancel_all(self) -> None:
        self.stop()

    def close(self) -> None:
        self.stop()


def build(ctx) -> BoardSource:
    return BoardSource(ctx.ingestor, ctx.hub, getattr(ctx, "device_manager", None))
