"""What a hunt keeps of its last 30 seconds, the devices like the one followed, and the power a beacon states."""

from dataclasses import replace

import pytest

from src.core.alerts import finder as finder_module
from src.core.alerts.finder import Heard, Marker, Radio
from src.core.ble_beacon import Calibration, calibration, structures
from src.core.field.hub import FieldHub
from src.core.field.observation import Observation
from src.core.field.security import SecurityLabel
from src.core.field.source import SourceRef

TAG, NEXT, THIRD = "C4:C1:38:0B:22:7F", "C4:C1:38:0B:22:80", "C4:C1:38:0B:22:81"
BOARD = SourceRef("board", "COM7")
IBEACON = bytes.fromhex("1aff4c000215" + "11" * 16 + "00010002" + "c5")
UID = bytes([0x15, 0x16, 0xAA, 0xFE, 0x00, 0xEC]) + bytes(16)
URL = bytes([0x07, 0x16, 0xAA, 0xFE, 0x10, 0xEE, 0x01, 0x61])
TLM = bytes([0x11, 0x16, 0xAA, 0xFE, 0x20]) + bytes(13)


class Bench:
    def __init__(self, monkeypatch):
        self.now = 1000.0
        monkeypatch.setattr(finder_module, "time", lambda: self.now)
        self.hub = FieldHub()
        self.finder = finder_module.Finder(self.hub, type("Nowhere", (), {"nearest": lambda self, at: None})())

    def hear(self, rssi=-60, address=TAG, type="random", name="Beacon", maker=76, payload=None, source=BOARD,
             late=0, name_hex=None):
        self.hub.publish("observation", replace(Observation.ble(
            address=address, address_type=type, name=name, rssi=rssi, heard_at=self.now - late,
            received_at=self.now, source=source, mfgr_id=maker, name_hex=name_hex),
            advertisement_hex=payload and payload.hex()))

    def follow(self, type="random"):
        return self.finder.begin(Radio("bluetooth", type, TAG))

    def lookalikes(self):
        return [row.radio.address for row in self.finder.look().candidates]


@pytest.fixture
def bench(monkeypatch):
    made = Bench(monkeypatch)
    yield made
    assert made.hub.callback_errors == 0


def test_forty_readings_a_second_keep_nine_hundred_rows_and_count_the_rest(bench):
    bench.follow()
    for number in range(1200):
        bench.now = 1000 + number / 40
        bench.hear(-60 - number % 2)
    look = bench.finder.look()
    assert len(look.history) == 900 and look.dropped == 300
    assert [look.history[0].n, look.history[-1].n] == [301, 1200]
    bench.now += 15
    assert bench.finder.look().dropped < 300
    bench.now += 16
    look = bench.finder.look()
    assert (look.history, look.dropped) == ((), 0)


def test_each_reading_is_kept_beside_the_smoothed_value_and_its_source(bench):
    bench.follow()
    bench.hear(-60)
    bench.now += 1
    bench.hear(-80, source=SourceRef("board", "COM8"))
    first, second = bench.finder.look().history
    assert first == Heard(1, 1000.0, "board:COM7", -60, -60)
    assert (second.source, second.raw) == ("board:COM8", -80) and -80 < second.smoothed <= -60


def test_a_reset_a_scale_and_a_move_each_leave_a_marker_and_every_reading(bench):
    bench.hear()
    bench.follow()
    bench.now += 1
    bench.hear(-50)
    bench.finder.trim_scale(4)
    bench.finder.mark_reset()
    bench.now += 1
    bench.hear(-51, NEXT)
    bench.finder.pin(f"bluetooth:random:{NEXT}")
    history = bench.finder.look().history
    assert [(row.what, row.value) for row in history if isinstance(row, Marker)] == [
        ("scale", "+4"), ("reset", ""), ("address", NEXT)]
    assert [row.raw for row in history if isinstance(row, Heard)] == [-60, -50, -51]
    assert [row.n for row in history] == list(range(1, 7))


def test_without_a_hunt_nothing_is_marked(bench):
    bench.finder.trim_scale(4)
    bench.finder.mark_reset()
    assert bench.finder.look().history == ()


def test_the_devices_like_the_one_followed_are_listed_from_the_start(bench):
    bench.hear()
    bench.follow()
    bench.hear(-70, NEXT)
    bench.hear(-70, THIRD, name="Other")
    bench.hub.publish("observation", Observation.wifi(
        address=THIRD, name="Beacon", security=SecurityLabel.of(""), channel=6, frequency_mhz=None, band="2.4",
        rssi=-60, heard_at=bench.now, received_at=bench.now, source=SourceRef("host_wifi", "wlan0")))
    look = bench.finder.look()
    assert look.comparable and bench.lookalikes() == [NEXT]
    other, = look.candidates
    assert (other.name, other.first_at, other.at, other.rssi) == ("Beacon", 1000.0, 1000.0, -70)
    bench.now += 31
    assert bench.lookalikes() == []


def test_a_hunt_that_has_nothing_to_compare_says_so(bench):
    bench.hear(name="", maker=None)
    bench.hear(-70, NEXT, name="", maker=None)
    look = bench.follow()
    assert not look.comparable and look.candidates == ()
    bench.finder.stop()
    assert not bench.finder.look().comparable
    bench.finder.begin(Radio("wifi", "", TAG))
    assert not bench.finder.look().comparable


def moved(bench, address=NEXT, type="random", name="Beacon"):
    bench.hear(-61, address, type, name)
    bench.hear(-62, address, type, name)
    return bench.finder.look().radio.address == address


def test_two_candidates_hold_the_move_until_one_falls_silent(bench):
    bench.hear()
    bench.follow()
    bench.now += 3
    for address in (NEXT, THIRD):
        assert not moved(bench, address)
    bench.now += 4
    assert not moved(bench)
    bench.now += 27
    assert bench.lookalikes() == [NEXT]
    assert moved(bench)


def test_one_heard_beside_the_device_is_listed_and_never_moved_to(bench):
    bench.hear()
    bench.follow()
    bench.hear(-61, NEXT)
    bench.now += 1
    bench.hear(-59)
    bench.now += 7
    assert not moved(bench)
    assert bench.lookalikes() == [NEXT]
    assert moved(bench, THIRD)


def test_a_late_report_shows_that_two_were_heard_together(bench):
    bench.hear()
    bench.follow()
    bench.now += 8
    bench.hear(-61, NEXT)
    bench.hear(-62, NEXT, late=9)
    assert not moved(bench)
    assert bench.finder.look().candidates[0].first_at == 999


def test_the_hunt_compares_the_name_and_maker_stated_last(bench):
    bench.hear()
    bench.follow()
    bench.now += 1
    bench.hear(name="Renamed", maker=None)
    bench.hear(late=1)
    assert bench.finder.look().name == "Renamed"
    bench.now += 7
    assert not moved(bench)
    assert bench.lookalikes() == []
    assert moved(bench, THIRD, name="Renamed")


def test_a_device_that_changed_its_name_is_no_lookalike(bench):
    bench.hear()
    bench.follow()
    bench.now += 7
    bench.hear(-61, NEXT)
    assert bench.lookalikes() == [NEXT]
    bench.hear(-62, NEXT, name="Other", maker=None)
    assert bench.lookalikes() == [] and bench.finder.look().radio.address == TAG


def test_a_name_is_one_name_whether_or_not_its_bytes_are_given(bench):
    bench.hear()
    bench.follow()
    bench.now += 7
    for rssi in (-61, -62):
        bench.hear(rssi, THIRD, type="public", name_hex=b"Beacon".hex(), source=SourceRef("qm_node", "aabbccddeeff"))
    assert bench.lookalikes() == [THIRD]


def test_a_lookalike_is_remembered_however_many_others_are_heard(bench):
    bench.hear()
    bench.follow()
    bench.hear(-61, NEXT)
    bench.now += 1
    bench.hear(-59)
    for number in range(600):
        bench.now += 0.1
        bench.hear(address=f"C2:00:00:00:{number // 256:02X}:{number % 256:02X}", name="", maker=None)
    assert bench.finder.look().crowded
    assert not moved(bench)
    assert bench.finder.look().candidates[0].first_at == 1000


def test_a_public_address_is_listed_and_never_moved_to(bench):
    bench.hear()
    bench.follow()
    bench.now += 7
    assert not moved(bench, type="public")
    assert bench.lookalikes() == [NEXT]


def test_a_pin_follows_the_candidate_and_starts_from_its_last_reading(bench):
    bench.hear()
    bench.follow()
    bench.hear(-75, NEXT)
    look = bench.finder.pin(f"bluetooth:random:{NEXT}")
    assert (look.radio.address, look.raw, look.state, look.moves) == (NEXT, -75, "live", 1)
    assert bench.lookalikes() == [TAG]


def test_a_pinned_device_that_states_no_type_is_never_left_for_another(bench):
    bench.hear()
    bench.follow()
    bench.hear(-75, NEXT, type="")
    assert bench.finder.pin(f"bluetooth::{NEXT}").radio == Radio("bluetooth", "", NEXT)
    bench.now += 7
    assert bench.finder.look().state == "coasting"
    assert not moved(bench, THIRD)
    bench.hear(-75, NEXT)
    bench.now += 7
    assert bench.finder.look().state == "searching"


@pytest.mark.parametrize("port", ["COM7", "COM8"])
def test_a_pin_leaves_the_readings_of_the_old_address_behind(bench, port):
    bench.hear()
    bench.follow()
    bench.hear(-75, NEXT)
    bench.now += 5
    bench.hear(-50, source=SourceRef("board", port))
    look = bench.finder.pin(f"bluetooth:random:{NEXT}")
    assert (look.state, look.heard, look.raw) == ("coasting", bench.now - 5, -75)


def test_a_pinned_device_is_measured_afresh(bench):
    for step in range(8):
        bench.now += 0.1
        bench.hear(-40 - step % 2)
    bench.follow()
    for step in range(8):
        bench.now += 0.1
        bench.hear(-40 - step % 2)
    bench.finder.trim_scale(4)
    bench.hear(-90, NEXT, payload=IBEACON)
    look = bench.finder.pin(f"bluetooth:random:{NEXT}")
    assert (look.smoothed, look.peak, look.level, look.trend, look.trim) == (-90, -90, 1, "--", 4)
    assert look.reference.radio.address == NEXT
    for _ in range(4):
        bench.now += 0.1
        bench.hear(-90, NEXT)
    assert (bench.finder.look().trend, bench.finder.look().smoothed) == ("STEADY", -90)
    assert len([row for row in bench.finder.look().history if isinstance(row, Heard)]) > 8


def test_a_move_measures_afresh_and_keeps_the_peak(bench):
    bench.hear(-40)
    bench.follow()
    bench.now += 7
    assert moved(bench)
    look = bench.finder.look()
    assert (look.smoothed, look.peak) == (-62, -40)


def test_a_pin_of_a_device_silent_for_a_while_waits_for_it(bench):
    bench.hear()
    bench.follow()
    bench.hear(-75, NEXT)
    bench.now += 11
    look = bench.finder.pin(f"bluetooth:random:{NEXT}")
    assert (look.state, look.smoothed, look.raw, look.peak) == ("waiting", None, None, None)


def test_the_hunt_waits_six_seconds_before_it_moves(bench):
    bench.hear()
    bench.follow()
    bench.now += 5.9
    assert bench.finder.look().state == "coasting"
    assert not moved(bench)
    bench.now = 1006.0
    assert bench.finder.look().state == "searching"
    assert moved(bench)


def test_a_pin_that_is_no_candidate_is_refused(bench):
    with pytest.raises(LookupError):
        bench.finder.pin(f"bluetooth:random:{NEXT}")
    bench.hear()
    bench.follow()
    bench.hear(-75, NEXT)
    bench.hear(-75, THIRD, name="Other")
    for id in (f"bluetooth:random:{THIRD}", f"bluetooth:random:{TAG}", f"bluetooth:public:{NEXT}"):
        with pytest.raises(LookupError):
            bench.finder.pin(id)
    bench.now += 31
    with pytest.raises(LookupError):
        bench.finder.pin(f"bluetooth:random:{NEXT}")
    assert bench.finder.look().radio.address == TAG


def test_a_payload_from_a_board_gives_the_reference_and_its_source(bench):
    bench.follow()
    bench.hear()
    assert bench.finder.look().reference is None
    bench.hear(payload=IBEACON)
    found = bench.finder.look().reference
    assert (found.stated, found.radio.address, found.source) == (Calibration("iBeacon", -59), TAG, "board:COM7")
    bench.hear(-61, payload=TLM)
    assert bench.finder.look().reference == found


@pytest.mark.parametrize("after", [TLM, None])
def test_the_power_stated_before_the_hunt_counts(bench, after):
    bench.hear(payload=IBEACON)
    bench.now += 1
    bench.hear(-61, payload=after)
    found = bench.follow().reference
    assert (found.stated, found.source) == (Calibration("iBeacon", -59), "board:COM7")


def test_a_pin_and_a_move_forget_the_power_of_the_old_address(bench):
    bench.hear(payload=IBEACON)
    assert bench.follow().reference
    bench.hear(-70, NEXT)
    assert bench.finder.pin(f"bluetooth:random:{NEXT}").reference is None
    bench.hear(-71, NEXT, payload=IBEACON)
    assert bench.finder.look().reference.radio.address == NEXT
    bench.now += 7
    assert moved(bench, THIRD)
    assert bench.finder.look().reference is None
    bench.hear(-63, THIRD, payload=UID)
    assert bench.finder.look().reference.stated == Calibration("Eddystone", -61)


@pytest.mark.parametrize("payload,stated", [
    (bytes([2, 1, 6]) + IBEACON, Calibration("iBeacon", -59)),
    (UID, Calibration("Eddystone", -61)), (URL, Calibration("Eddystone", -59)), (TLM, None),
    (b"", None), (bytes([2, 1, 6]), None), (IBEACON[:-1], None), (bytes([3, 0x16, 0xAA, 0xFE]), None),
    (IBEACON + bytes(3), Calibration("iBeacon", -59)), (IBEACON + bytes([0, 1]), None),
])
def test_a_beacon_states_its_power_at_one_metre(payload, stated):
    assert calibration(payload) == stated


def test_a_payload_is_walked_to_its_end_or_refused():
    assert structures(bytes([2, 1, 6, 1, 9])) == [(1, b"\x06"), (9, b"")]
    assert structures(bytes([2, 1])) is None
