"""Receive-only ASTM F3411 Remote-ID events from the drone_mesh_mapper profile
(colonelpanichacks/drone-mesh-mapper). The detector decodes Wi-Fi broadcasts and reports
them over serial. This parser has no command channel and creates no frames.

src.core.remote_id reads full USB-Serial JSON or the shorter Meshtastic text pair. A
Pilot line carries only operator position, so use the most recent Drone line's MAC. Both
formats yield drone_found for DroneWatchModel. target_ingest leaves these out of the
shared Target pool and AutoRouter.

The decoder follows firmware snprintf formats. Live hardware remains unverified.
"""
from __future__ import annotations

from enum import Enum
from typing import Annotated

from src.core.remote_id import parse_detection_json, parse_mesh_line
from src.protocols.base import BaseProtocol, CommandInfo
from src.protocols.events import Event, Length, LineKind, Range, TextLine, record

_Text = Annotated[str, Length(0, 65536)]
_Signed = Annotated[int, Range(-(2**31), 2**31 - 1)]


class DroneSource(Enum):
    USB = "usb"
    MESH = "mesh"


@record
class DroneFound(Event):
    OLD = "drone_found"
    OLD_KEYS = {key: key for key in (
        "mac", "basic_id", "rssi", "drone_lat", "drone_long", "drone_altitude",
        "pilot_lat", "pilot_long", "has_drone_location", "has_pilot_location", "label", "source",
    )}
    mac: _Text
    basic_id: _Text
    rssi: _Signed | None
    drone_lat: float | None
    drone_long: float | None
    drone_altitude: _Signed | None
    pilot_lat: float | None
    pilot_long: float | None
    has_drone_location: bool
    has_pilot_location: bool
    label: _Text
    source: DroneSource


class DroneMeshProtocol(BaseProtocol):
    """Parser for the drone-mesh-mapper passive Remote-ID detector (receive-only, no CLI)."""

    driver_type = "controlmap"           # passive sensor: no text CLI (mirrors FlockYouProtocol)
    capabilities = frozenset({"wifi"})   # a WiFi Remote-ID (ASTM F3411) receiver

    def __init__(self) -> None:
        super().__init__()
        # A Meshtastic ``Pilot:`` line carries only the operator position; correlate it onto the
        # MAC of the most recent ``Drone:`` line (firmware emits Drone then Pilot for one drone).
        self._last_mesh_mac = ""

    @property
    def protocol_name(self) -> str:
        return "drone-mesh"

    def parse_line(self, line: str) -> Event | None:
        text = (line or "").strip()
        if not text:
            return None
        if text.startswith("{"):
            det = parse_detection_json(text)
            if det is not None:
                return DroneFound.of(
                    "drone_mesh", source=DroneSource.USB, mac=det.mac, basic_id=det.basic_id,
                    rssi=det.rssi, drone_lat=det.drone_lat, drone_long=det.drone_long,
                    drone_altitude=det.drone_altitude, pilot_lat=det.pilot_lat,
                    pilot_long=det.pilot_long, has_drone_location=det.has_drone_location,
                    has_pilot_location=det.has_pilot_location, label=det.label,
                )
            if '"heartbeat"' in text:
                message = str(line) if len(line) > 65536 else "drone detector heartbeat"
                return TextLine.of("drone_mesh", kind=LineKind.INFO, text=message)
            return None

        mesh = parse_mesh_line(text)
        if mesh is None:
            return None
        if mesh["kind"] == "drone":
            self._last_mesh_mac = mesh["mac"]
        elif not self._last_mesh_mac:
            return None
        return DroneFound.of(
            "drone_mesh", source=DroneSource.MESH, mac=self._last_mesh_mac,
            label=self._last_mesh_mac, basic_id="", rssi=mesh.get("rssi"),
            drone_lat=mesh.get("drone_lat"), drone_long=mesh.get("drone_long"),
            drone_altitude=None, pilot_lat=mesh.get("pilot_lat"), pilot_long=mesh.get("pilot_long"),
            has_drone_location=bool(mesh.get("drone_lat") and mesh.get("drone_long")),
            has_pilot_location=bool(mesh.get("pilot_lat") and mesh.get("pilot_long")),
        )

    def get_commands(self) -> list[CommandInfo]:
        return []

    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        if args:
            return f"{cmd} " + " ".join(str(v) for v in args.values())
        return cmd

    def identify(self, line: str) -> bool:
        low = (line or "").lower()
        if '"drone_lat"' in low and '"basic_id"' in low:
            return True   # the USB-Serial JSON detection line
        if '"heartbeat"' in low and "device is active" in low:
            return True   # the detector's keepalive
        return low.startswith("drone:") and "rssi:" in low   # the Meshtastic relay line
