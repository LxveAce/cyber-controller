"""Receive-only readings reach both the feed and the old observer once."""

import pytest

from src.core.serial_handler import _CappedLine
from src.protocols import events, get_protocol
from src.protocols.events import LineKind, TextLine
from tests.test_feed_tap import listen, settle
from tests.test_feed_tap import rig as rig


def test_presence_reaches_both_readers_and_never_enters_the_pool(rig):
    ingestor, connection = rig.wire(get_protocol("csi-sensor"))
    old = []
    ingestor.add_event_observer(lambda event, port: old.append(event))
    inbox = listen(ingestor.feed)
    line = "csi presence=1 motion=0.42 conf=0.82 node=desk"
    connection.feed(line)
    settle(ingestor.feed)

    (view,) = old
    assert view.event_type == "sensing_verdict"
    assert view.data == dict(presence=True, motion=0.42, confidence=0.82, tier="proven",
                             node_id="desk")
    assert len(inbox.records) == 1
    assert view.event is inbox.records[0]
    assert view.raw == line and not hasattr(view.event, "raw")
    assert rig.pool.count == 0


@pytest.mark.parametrize(("firmware", "line", "name", "fields"), [
    ("dragon-detector", "ALERT Beacon: Door / -63 dBm / signal", "dragon_alert",
     dict(title="Beacon", name="Door", rssi=-63, evidence="signal")),
    ("dragon-detector", "BADGE_INFO v1", "dragon_info", {"version": "v1"}),
    ("drone-mesh", '{"mac":"ab","rssi":0}', "drone_found",
     dict(mac="ab", basic_id="", rssi=0, drone_lat=0.0, drone_long=0.0, drone_altitude=0,
          pilot_lat=0.0, pilot_long=0.0, has_drone_location=False, has_pilot_location=False,
          label="ab", source="usb")),
    ("flock-you", '{"mac_address":"ab:cd:ef:00:11:22","frequency":2437}', "alpr_found",
     dict(mac="AB:CD:EF:00:11:22", ssid="", oui="", detection_method="", frequency="2437")),
])
def test_a_single_publication_and_old_view(rig, firmware, line, name, fields):
    ingestor, connection = rig.wire(get_protocol(firmware))
    old = []
    ingestor.add_event_observer(lambda event, port: old.append(event))
    inbox = listen(ingestor.feed)
    connection.feed(line)
    settle(ingestor.feed)

    (view,) = old
    event, heard = inbox.only()
    assert view.event is event and view.heard == heard
    assert (view.event_type, view.data, view.raw) == (name, fields, line)
    assert not hasattr(event, "raw")
    assert rig.pool.count == (name == "alpr_found")


def test_status_limit_counts_the_prefix(rig, monkeypatch, caplog):
    parser = get_protocol("flock-you")
    prefix = "[flockyou] "
    ingestor, connection = rig.wire(parser)
    old, heard = [], []
    ingestor.add_event_observer(lambda event, port: old.append(event))
    inbox = listen(ingestor.feed)
    monkeypatch.setattr(parser.hearing, "heard", heard.append)
    monkeypatch.setattr(events, "_told", set())
    lines = [_CappedLine((prefix + "private").ljust(n, "x")) for n in (80, 65536, 65537)]
    lines.extend([lines[-1], prefix + "ready"])
    for line in lines:
        connection.feed(line)
    settle(ingestor.feed)

    assert heard == lines
    accepted = [lines[0], lines[1], lines[-1]]
    assert [view.raw for view in old] == accepted
    assert inbox.records == [TextLine(text=line[len(prefix):], kind=LineKind.INFO)
                             for line in accepted]
    assert all(type(row.text) is str and not hasattr(row, "raw") for row in inbox.records)
    (message,) = caplog.messages
    assert "flock_you gave no TextLine" in message and "private" not in message
