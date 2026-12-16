"""Offline Bluetooth controller timelines from synthetic H4 records."""

import io
import struct

import pytest

from src.core.ble_beacon import parse_eddystone, parse_ibeacon
from src.core.toolkit.bt_sessions import BtObservation, BtSessions, ControllerTrace
from src.core.toolkit.hci_reader import HciReader


HEADER = b"btsnoop\0" + struct.pack(">II", 1, 1002)
EPOCH_US = 0x00DC_DDB3_0F2F_8000
ADDRESS = bytes.fromhex("a1b2c3d4e5f6")


def record(packet, at_us, drops=0):
    return struct.pack(">IIIIQ", len(packet), len(packet), 1, drops,
                       EPOCH_US + at_us) + packet


def event(code, params):
    return bytes((4, code, len(params))) + params


def le(address):
    payload = b"\x02\x01\x06"
    return event(0x3E, b"\x02\x01\x00\x01" + address +
                 bytes((len(payload),)) + payload + b"\xc0")


def classic(address):
    return event(0x02, b"\x01" + address + b"\x01\x00\x01\x02\x03\x04\x05")


def trace(session, packets, signals):
    capture = HEADER + b"".join(record(*packet) for packet in packets)
    observations = tuple(BtObservation(item, signal) for item, signal in zip(
        HciReader(io.BytesIO(capture), source=session).records(), signals, strict=True))
    return ControllerTrace("controller-a", session, observations)


def test_reused_address_stays_capture_local_and_drop_breaks_chart():
    first = trace("capture-one", [
        (classic(ADDRESS), 1_000, 0),
        (le(ADDRESS), 2_000, 0),
        (le(ADDRESS), 3_000, 2),
        (le(ADDRESS), 4_000, 2),
    ], [-61, -67, -81, -70])
    second = trace("capture-two", [(le(ADDRESS), 10_000, 0)], [-55])
    timeline, = BtSessions.summarize((first, second))

    assert timeline.controller == "controller-a"
    assert [(i.session, i.alias, i.start_ns, i.end_ns, i.event_count,
             i.rssi_min_dbm, i.rssi_max_dbm) for i in timeline.intervals] == [
        ("capture-one", "peer-1", 1_000_000, 2_000_000, 2, -67, -61),
        ("capture-one", "peer-1", 3_000_000, 4_000_000, 2, -81, -70),
        ("capture-two", "peer-1", 10_000_000, 10_000_000, 1, -55, -55),
    ]
    assert [(g.session, g.start_ns, g.end_ns, g.missing_records, g.reason)
            for g in timeline.gaps] == [
        ("capture-one", 2_000_000, 3_000_000, 2, "dropped")]
    assert timeline.event_counts == {"classic_inquiry": 1, "le_advertisement": 4}
    assert (timeline.rssi_min_dbm, timeline.rssi_max_dbm) == (-81, -55)
    assert ADDRESS.hex() not in repr(timeline)


def test_time_gap_and_controller_separation_without_fabricated_signal():
    first = trace("one", [(le(ADDRESS), 1, 0), (le(ADDRESS), 10_000_000, 0)],
                  [None, None])
    second = ControllerTrace("controller-b", "two", trace(
        "two", [(classic(ADDRESS), 2, 0)], [None]).observations)
    a, b = BtSessions.summarize((first, second), gap_ns=1_000_000_000)
    assert len(a.intervals) == 2
    assert a.gaps[0].reason == "unobserved"
    assert a.gaps[0].missing_records == 0
    assert a.rssi_min_dbm is a.rssi_max_dbm is None
    assert b.event_counts == {"classic_inquiry": 1}
    assert b.gaps == ()


def test_rejects_mixed_or_repeated_sessions_and_reversed_clock():
    one = trace("one", [(le(ADDRESS), 2, 0)], [None])
    with pytest.raises(ValueError, match="unique"):
        BtSessions.summarize((one, one))
    with pytest.raises(ValueError, match="another session"):
        ControllerTrace("controller-a", "other", one.observations)
    with pytest.raises(ValueError, match="capture order"):
        trace("one", [(le(ADDRESS), 2, 0), (le(ADDRESS), 1, 0)], [None, None])


def test_initial_drop_count_is_visible_without_inventing_start_time():
    first = trace("one", [(le(ADDRESS), 100, 3)], [None])
    timeline, = BtSessions.summarize((first,))
    assert [(gap.start_ns, gap.end_ns, gap.missing_records) for gap in timeline.gaps] == [
        (100_000, 100_000, 3)]


def test_existing_beacon_decoders_on_synthetic_advertisements():
    manufacturer = (b"\x4c\x00\x02\x15" + bytes(range(16)) +
                    b"\x00\x01\x00\x02\xc5")
    service = b"\x00\xec" + bytes(range(10)) + bytes(range(6))
    assert parse_ibeacon(manufacturer).major == 1
    assert parse_eddystone(service)["frame"] == "uid"
