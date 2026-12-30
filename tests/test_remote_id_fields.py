import json

import pytest

from src.core.drive import board_feed
from src.core.observe.feed import Heard, Link
from src.core.remote_id import detection_from_fields
from src.protocols.drone_mesh import DroneFound, DroneMeshProtocol

HEARD = Heard(session=1, seq=1, port="board", firmware="drone-mesh", link=Link.WIRED,
              at=0, wall=1700000000)
MAC = "AA:BB:CC:DD:EE:FF"


@pytest.mark.parametrize("mac", [None, False, 123, [], {}])
def test_nontext_mac_cannot_make_a_report(mac):
    assert detection_from_fields({"mac": mac, "basic_id": "X1"}) is None


@pytest.mark.parametrize("value", [False, [], {}, 123])
def test_nontext_id_does_not_raise_notice_confidence(value):
    event = DroneMeshProtocol().parse_line(json.dumps({"mac": MAC, "basic_id": value}))
    assert isinstance(event, DroneFound)
    assert event.basic_id == "" and event.label == MAC.lower()
    assert board_feed._detector(event, HEARD, "drive").confidence == "medium"


def test_broken_pilot_position_keeps_the_drone_notice():
    event = DroneMeshProtocol().parse_line(
        '{"mac":"aa:bb:cc:dd:ee:ff","drone_lat":1.5,"drone_long":12.5,'
        '"pilot_lat":NaN,"pilot_long":8.0}'
    )
    assert isinstance(event, DroneFound)
    assert event.has_drone_location and (event.drone_lat, event.drone_long) == (1.5, 12.5)
    assert not event.has_pilot_location and (event.pilot_lat, event.pilot_long) == (0.0, 0.0)
    assert board_feed._detector(event, HEARD, "drive").confidence == "high"


def test_broken_drone_position_keeps_the_pilot_position_and_text_id():
    report = detection_from_fields(dict(
        mac=MAC, basic_id="X1", drone_lat=10, drone_long=float("-inf"), pilot_lat=23, pilot_long=45,
    ))
    assert report is not None and report.label == "X1"
    assert not report.has_drone_location and (report.drone_lat, report.drone_long) == (0.0, 0.0)
    assert report.has_pilot_location and (report.pilot_lat, report.pilot_long) == (23.0, 45.0)
