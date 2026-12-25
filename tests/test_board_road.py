from contextlib import contextmanager
from dataclasses import replace
from time import time
from types import SimpleNamespace

import pytest

from src.core.drive import board_feed
from src.core.field.hub import FieldHub
from src.core.field.observation import Observation
from src.core.field.source import SourceRef
from src.core.observe.bridge import typed
from src.core.observe.feed import EventFeed, Heard, Link
from src.protocols.dragon_detector import NAME as DRAGON
from src.protocols.quartermaster_node import NAME as QUARTERMASTER

MAC = "02:00:00:00:00:AB"
AP = dict(bssid=MAC, ssid="test", channel=6, rssi=-42, encryption="WPA2")
CLIENT = dict(client_mac=MAC, rssi=-57)
BLE = dict(mac=MAC, name="watch", rssi=-50, type="random")
REPORT = dict(label="tag", addressable=False, format="live", rssi=-60)

HEARD = Heard(session=1, seq=9, port="board", firmware="test", link=Link.WIRED,
              at=55.0, wall=123.5)
BASE = Observation(
    kind="wifi", address=MAC, address_type="", name="", name_hex=None, auth="", auth_raw=None,
    channel=None, frequency_mhz=None, band="", rssi=-57, rssi_estimated=False, flags=None,
    mfgr_id=None, rcois="", heard_at=100.0, received_at=100.0, lat=None, lon=None, alt_m=None,
    accuracy_m=None, source=SourceRef("board", "board", "", None, False), session_id="drive",
    seq=None, advertisement_hex=None, label=None,
)
OLD_AP = replace(BASE, name="test", auth="WPA2", channel=6, rssi=-42)
OLD_BLE = replace(BASE, kind="ble", name="watch", address_type="random", rssi=-50)
OLD_REPORT = replace(BASE, kind="ble", name="tag", label="tag", address=None, rssi=-60)


class BoardInput:
    def __init__(self):
        self.feed = EventFeed()
        self.feed.open(1)
        self.sequence = 0

    def publish(self, kind, data, port="board", *, firmware="test", wall=None):
        self.sequence += 1
        heard = replace(HEARD, port=port, seq=self.sequence, firmware=firmware,
                        wall=time() if wall is None else wall)
        self.feed.publish(typed(kind, data), heard, "")
        assert self.feed.idle(5)


@contextmanager
def board_rows(session_id):
    inputs = BoardInput()
    hub = FieldHub()
    rows = []
    hub.subscribe("observation", rows.append)
    source = board_feed.BoardSource(inputs, hub)
    source.start(session_id, {})
    try:
        yield inputs, rows
    finally:
        source.stop()


@pytest.fixture
def road():
    feed = EventFeed()
    feed.open(1)
    hub = FieldHub()
    rows = []
    hub.subscribe("observation", rows.append)
    source = board_feed.BoardSource(SimpleNamespace(feed=feed), hub,
                                    SimpleNamespace(list_connected=lambda: [SimpleNamespace(port="board")]))
    yield SimpleNamespace(source=source, feed=feed, hub=hub, rows=rows)
    feed.shutdown()


def receive(road, kind, data):
    road.source.start("drive", {})
    road.feed.publish(typed(kind, data), HEARD, "private-marker")
    assert road.feed.idle(2)
    assert road.feed.handlers()[0].failed == 0
    return road.rows


@pytest.mark.parametrize("kind, data, old", [
    ("ap_found", AP, OLD_AP),
    ("client_found", CLIENT, BASE),
    ("ble_found", BLE, OLD_BLE),
    ("ble_observation", REPORT, OLD_REPORT),
    ("ap_found", dict(AP, name_incomplete=True), replace(OLD_AP, name="")),
])
def test_board_rows_keep_their_fields_and_use_the_readers_clock(road, kind, data, old):
    rows = receive(road, kind, data)
    assert rows == [replace(old, received_at=HEARD.wall, heard_at=HEARD.wall)]
    assert "private-marker" not in repr(rows)


@pytest.mark.parametrize("kind, data, old, expected", [
    pytest.param("ap_found", dict(AP, ssid="x" * 65), replace(OLD_AP, name="x" * 64),
                 replace(OLD_AP, name=""), id="omit-cut-network-name"),
    pytest.param("ble_found", dict(BLE, name="x" * 65, label="tag"),
                 replace(OLD_BLE, name="x" * 64, label="tag"),
                 replace(OLD_BLE, name="tag", label="tag"), id="prefer-label-to-cut-name"),
    pytest.param("ble_found", dict(BLE, label="x" * 65), replace(OLD_BLE, label="x" * 64),
                 OLD_BLE, id="omit-cut-device-label"),
    pytest.param("ble_observation", dict(REPORT, label="x" * 65),
                 replace(OLD_REPORT, name="x" * 64, label="x" * 64), None,
                 id="refuse-cut-report-label"),
    pytest.param("ap_found", dict(AP, encryption="W" * 161), ValueError("invalid Observation.auth"),
                 replace(OLD_AP, auth=""), id="keep-sighting-with-unknown-security"),
    pytest.param("ap_found", dict(AP, encryption=3), ValueError("invalid Observation.auth"),
                 replace(OLD_AP, auth="3"), id="keep-numeric-security-as-text"),
])
def test_intended_change_from_the_dictionary_reader(road, kind, data, old, expected):
    rows = receive(road, kind, data)
    assert expected != old
    if expected is None:
        assert rows == []
        assert road.source.status()["dropped"] == 1
    else:
        assert rows == [replace(expected, received_at=HEARD.wall, heard_at=HEARD.wall)]


def test_board_fields_reach_the_recorder_whole(road):
    ap, = receive(road, "ap_found", dict(bssid=MAC.replace(":", "-"), ch=11, band="2.4",
                                        encryption="W" * 160))
    assert (ap.address, ap.channel, ap.band, ap.auth, ap.rssi) == (MAC, 11, "2.4", "W" * 160, None)
    _, device = receive(road, "ble_found", dict(BLE, company=123, type="unknown"))
    assert (device.mfgr_id, device.address_type) == (123, "")


def test_invalid_readings_and_truncated_reports_are_refusals(road):
    for data in (dict(AP, rssi=1), dict(AP, channel=234)):
        assert not receive(road, "ap_found", data)
    assert not receive(road, "ble_observation", dict(REPORT, label_truncated=True))
    assert road.source.status()["dropped"] == 3


def test_only_selected_board_sightings_reach_the_hub(road):
    road.source.start("drive", {"ports": ["board"]})
    for heard in (replace(HEARD, firmware=DRAGON), replace(HEARD, firmware=QUARTERMASTER),
                  replace(HEARD, port="other")):
        road.feed.publish(typed("ap_found", AP), heard, "")
    road.feed.publish(typed("rogue_ap", AP), HEARD, "")
    road.feed.publish(typed("ap_found", dict(index=1, run=1)), HEARD, "")
    assert road.feed.idle(2)
    assert not road.rows and road.source.status()["dropped"] == 0
    assert road.feed.handlers()[0].failed == 0
