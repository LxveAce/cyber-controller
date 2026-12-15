"""Forward parsed board sightings to the field hub."""

import time
from threading import RLock

from src.core.field.observation import Observation


_KINDS = {
    "ap_found": "wifi",
    "client_found": "wifi",
    "ble_found": "ble",
    "ble_observation": "ble",
}


def _observation(kind, data, port, session_id):
    if kind == "ap_found":
        address = data.get("bssid")
        name = "" if data.get("name_incomplete") else data.get("ssid")
    elif kind == "client_found":
        address = data.get("client_mac") or data.get("mac")
        name = ""
    else:
        address = data.get("mac") or data.get("addr") or data.get("address")
        name = data.get("name") or data.get("label")

    now = time.time()
    address_type = data.get("address_type") or data.get("type")
    return Observation.from_json(dict(
        kind=_KINDS[kind], address=address,
        address_type=address_type if address_type in ("public", "random") else "",
        name=(name or "")[:64], name_hex=data.get("name_hex"),
        auth=data.get("encryption") or data.get("enc") or data.get("auth") or "",
        channel=data.get("channel") or None, frequency_mhz=data.get("frequency_mhz"),
        band=data.get("band") or "", rssi=data.get("rssi"), rssi_estimated=False,
        flags=data.get("flags"), mfgr_id=data.get("mfgr_id"), rcois=data.get("rcois") or "",
        heard_at=data.get("heard_at", now), received_at=now,
        source=dict(family="board", id=port, via="", hops=None, air=False),
        session_id=session_id, advertisement_hex=data.get("advertisement_hex"),
    ))


class BoardSource:
    def __init__(self, ingestor, hub):
        self._ingestor = ingestor
        self._hub = hub
        self._lock = RLock()
        self._observer = None
        self._session_id = None
        self._dropped = 0

    def status(self) -> dict:
        with self._lock:
            available = self._ingestor is not None
            return dict(ok=available, reason="" if available else "Board input unavailable.",
                        running=self._observer is not None, session_id=self._session_id,
                        dropped=self._dropped)

    def start(self, session_id: str | None, request: dict) -> dict:
        def observe(event, port):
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
                    # Label-only BLE reports have no address to put in an Observation.
                    self._dropped += 1
                    return
            self._hub.publish("observation", item)

        with self._lock:
            if self._ingestor is not None and self._observer is None:
                self._ingestor.add_event_observer(observe)
                self._observer = observe
                self._session_id = session_id
                self._dropped = 0
            return self.status()

    def stop(self) -> dict:
        with self._lock:
            if self._observer is not None:
                self._ingestor.remove_event_observer(self._observer)
                self._observer = None
                self._session_id = None
            return self.status()

    def cancel_all(self) -> None:
        self.stop()

    def close(self) -> None:
        self.stop()


def build(ctx) -> BoardSource:
    return BoardSource(ctx.ingestor, ctx.hub)
