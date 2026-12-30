"""Passive Remote ID parsing uses firmware examples from remoteid-mesh/src/main.cpp. Nothing
transmits.
"""
from __future__ import annotations

import json

import pytest

from src.core.cross_comm import EventBus, TargetPool
from src.core.target_ingest import TargetIngestor
from src.protocols import drone_mesh
from src.protocols.base import ParsedEvent
from src.protocols.drone_mesh import DroneMeshProtocol
from src.protocols.events import LineKind, TextLine

# A complete USB-Serial detection line as the firmware emits it (both drone + pilot positions).
_FULL = (
    '{"mac":"aa:bb:cc:dd:ee:ff", "rssi":-63, "drone_lat":37.774929, "drone_long":-122.419418, '
    '"drone_altitude":152, "pilot_lat":37.775100, "pilot_long":-122.420000, '
    '"basic_id":"1581F5XYZ0000000ABCD"}'
)
_HEARTBEAT = '{"heartbeat":"Device is active and running."}'


def test_usb_json_detection_becomes_drone_found():
    ev = DroneMeshProtocol().parse_line(_FULL)
    assert ev == drone_mesh.DroneFound(
        mac="aa:bb:cc:dd:ee:ff", basic_id="1581F5XYZ0000000ABCD", rssi=-63,
        drone_lat=37.774929, drone_long=-122.419418, drone_altitude=152,
        pilot_lat=37.775100, pilot_long=-122.420000,
        has_drone_location=True, has_pilot_location=True,
        label="1581F5XYZ0000000ABCD", source=drone_mesh.DroneSource.USB)


def test_heartbeat_is_info_not_a_detection():
    ev = DroneMeshProtocol().parse_line(_HEARTBEAT)
    assert ev == TextLine(kind=LineKind.INFO, text="drone detector heartbeat")


def test_non_detection_lines_are_rejected():
    p = DroneMeshProtocol()
    assert p.parse_line("") is None
    assert p.parse_line("random boot chatter") is None
    assert p.parse_line('{"rssi":-63}') is None          # JSON with no mac -> not a detection
    assert p.parse_line('{"mac":"aa:bb", "rssi":}') is None  # malformed JSON


def test_mesh_relay_drone_then_pilot_correlates_on_mac():
    p = DroneMeshProtocol()
    drone = p.parse_line(
        "Drone: aa:bb:cc:dd:ee:ff RSSI:-63 https://maps.google.com/?q=37.774929,-122.419418")
    assert isinstance(drone, drone_mesh.DroneFound)
    assert drone.source is drone_mesh.DroneSource.MESH
    assert drone.mac == "aa:bb:cc:dd:ee:ff" and drone.rssi == -63
    assert drone.has_drone_location and not drone.has_pilot_location
    assert (drone.drone_lat, drone.drone_long) == (37.774929, -122.419418)
    assert drone.drone_altitude is drone.pilot_lat is drone.pilot_long is None
    pilot = p.parse_line("Pilot: https://maps.google.com/?q=37.775100,-122.420000")
    assert isinstance(pilot, drone_mesh.DroneFound)
    assert pilot.mac == drone.mac and pilot.source is drone.source
    assert (pilot.pilot_lat, pilot.pilot_long) == (37.775100, -122.420000)
    assert pilot.has_pilot_location and not pilot.has_drone_location
    assert pilot.rssi is pilot.drone_lat is pilot.drone_long is pilot.drone_altitude is None
    assert {"rssi", "drone_lat", "drone_long", "drone_altitude"}.isdisjoint(pilot.data)


def test_mesh_without_a_fix_does_not_invent_coordinates():
    event = DroneMeshProtocol().parse_line("Drone: aa:bb:cc:dd:ee:ff RSSI:-63")
    assert event.drone_lat is event.drone_long is None
    assert not event.has_drone_location


@pytest.mark.parametrize("field", ["mac", "basic_id"])
def test_identifier_and_label_length(field):
    parse = DroneMeshProtocol().parse_line
    value = "x" * 65536
    event = parse(json.dumps({"mac": "ab", field: value}))
    assert getattr(event, field) == event.label == value
    assert parse(json.dumps({"mac": "ab", field: value + "x"})) is None


@pytest.mark.parametrize("field", ["rssi", "drone_altitude"])
def test_signed_reading_limits(field):
    parse = DroneMeshProtocol().parse_line
    for limit in (-(2**31), 2**31 - 1):
        assert getattr(parse(json.dumps({"mac": "ab", field: limit})), field) == limit
    for outside in (-(2**31) - 1, 2**31):
        assert parse(json.dumps({"mac": "ab", field: outside})) is None


def test_mesh_pilot_line_with_no_preceding_drone_is_dropped():
    # A pilot report alone cannot identify a drone.
    assert DroneMeshProtocol().parse_line(
        "Pilot: https://maps.google.com/?q=37.7,-122.4") is None


def test_identify():
    p = DroneMeshProtocol()
    assert p.identify(_FULL) is True
    assert p.identify(_HEARTBEAT) is True
    assert p.identify("Drone: aa:bb:cc:dd:ee:ff RSSI:-63") is True
    assert p.identify("some other firmware banner") is False
    assert p.identify('{"event":"detection","mac_address":"AA:BB"}') is False  # that's Flock-You's


def test_no_commands_passive_detector():
    assert DroneMeshProtocol().get_commands() == []


def test_drone_found_is_not_routed_into_the_shared_target_pool():
    # Drone sightings must stay out of the shared target pool.
    ing = TargetIngestor(TargetPool(EventBus()))
    ev = ParsedEvent(event_type="drone_found",
                     data={"mac": "aa:bb:cc:dd:ee:ff", "basic_id": "X"}, raw=_FULL)
    assert ing._event_to_target(ev, "COM3") is None
