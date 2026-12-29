import sys
from dataclasses import replace
from threading import Event
from types import SimpleNamespace

import pytest

from src.core.alerts import finder as finder_module
from src.core.alerts.finder import Radio
from src.core.field.hub import FieldHub
from src.core.field.observation import Observation
from src.core.field.security import SecurityLabel
from src.core.field.source import SourceRef
from src.core.hostradio import ble_host


class Hub:
    def subscribe(self, channel, callback):
        assert channel == "observation"
        self.callback = callback
        return lambda: None


class Position:
    def nearest(self, when):
        return SimpleNamespace(lat=40.0, lon=-73.0, sure=True)


def observation(when, rssi, address="AA:BB", source="one", kind="wifi", **extras):
    return SimpleNamespace(heard_at=when, rssi=rssi, address=address, kind=kind,
                           source=SimpleNamespace(family="host_wifi", id=source),
                           address_type=extras.get("address_type", ""),
                           name=extras.get("name", ""), mfgr_id=extras.get("mfgr_id"),
                           name_hex=extras.get("name_hex"))


def test_signal_states_and_levels(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(finder_module, "time", lambda: clock[0])
    hub = Hub()
    finder = finder_module.Finder(hub, Position())
    finder.start("aa:bb")
    assert finder.read()["state"] == "starting"
    clock[0] += 0.3
    assert finder.read()["state"] == "listening"
    for _ in range(3):
        clock[0] += 0.1
        hub.callback(observation(clock[0], -60))
    assert finder.read()["state"] == "live"
    assert finder.read()["peak"] is not None
    assert finder.read()["trail"]
    clock[0] += 4
    assert finder.read()["state"] == "coasting"
    clock[0] += 13
    assert finder.read()["state"] == "lost"
    assert finder.read()["smoothed"] is None


def test_each_heat_level(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(finder_module, "time", lambda: clock[0])
    for level, rssi in enumerate((-90, -75, -67, -59, -51, -43, -35)):
        hub = Hub()
        finder = finder_module.Finder(hub, Position())
        finder.start("aa:bb")
        for _ in range(3):
            clock[0] += 0.1
            hub.callback(observation(clock[0], rssi))
        assert finder.read()["level"] == level


def test_rejects_stale_and_unrelated_readings(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(finder_module, "time", lambda: clock[0])
    hub = Hub()
    finder = finder_module.Finder(hub, Position())
    with pytest.raises(ValueError):
        finder.start(" ")
    finder.start("aa:bb")
    hub.callback(observation(100, -40, address="CC:DD"))
    hub.callback(observation(80, -40))
    hub.callback(observation(100, 10))
    assert finder.read()["peak"] is None
    hub.callback(observation(100, -60, source="one"))
    hub.callback(observation(100, -50, source="two"))
    assert len(finder.read()["sources"]) == 2


def test_one_like_the_followed_device_is_counted_and_not_followed(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(finder_module, "time", lambda: clock[0])
    hub = Hub()
    finder = finder_module.Finder(hub, Position())
    finder.start("aa:bb")
    hub.callback(observation(100, -60, kind="ble", address_type="random", name="Beacon", mfgr_id=76))
    clock[0] = 107.0
    assert finder.read()["state"] == "searching"
    hub.callback(observation(107, -59, address="CC:DD", kind="ble", name="Other", mfgr_id=76))
    assert finder.read()["address"] == "AA:BB"
    hub.callback(observation(107, -59, address="CC:DD", kind="ble", name="Beacon", mfgr_id=76))
    assert finder.read()["address"] == "AA:BB"
    hub.callback(observation(107, -58, address="CC:DD", kind="ble", name="Beacon", mfgr_id=76))
    read = finder.read()
    assert (read["address"], read["moves"], read["state"], read["lookalikes"]) == ("AA:BB", 0, "searching", 1)


class Clock:
    """One clock for the Finder and the Bluetooth scanner."""

    def __init__(self, monkeypatch):
        self.now = 1000.0
        monkeypatch.setattr(finder_module, "time", lambda: self.now)
        monkeypatch.setattr(ble_host, "time", lambda: self.now)


@pytest.fixture
def clock(monkeypatch):
    return Clock(monkeypatch)


@pytest.fixture
def hub():
    return FieldHub()


@pytest.fixture
def finder(clock, hub):
    return finder_module.Finder(hub, Position())


TAG = "A4:C1:38:0B:22:7F"
OTHER = "A4:C1:38:0B:22:80"
BOARD = SourceRef("board", "COM7")


def wifi(clock, rssi=-60, address=TAG, source=None, name="Shed", channel=6, heard=None):
    heard = clock.now if heard is None else heard
    return Observation.wifi(
        address=address, name=name, security=SecurityLabel.of(""), channel=channel,
        frequency_mhz=None, band="2.4", rssi=rssi, heard_at=heard, received_at=heard,
        source=source or SourceRef("host_wifi", "wlan0"))


def bluetooth(clock, rssi=-60, address=TAG, type="", source=BOARD, name="", maker=None,
              label=None, heard=None):
    heard = clock.now if heard is None else heard
    row = Observation.ble(address=address, address_type=type, name=name, rssi=rssi, heard_at=heard,
                          received_at=heard, source=source, mfgr_id=maker)
    return row if label is None else replace(row, address=None, label=label)


def rows(finder):
    return [(row.radio.kind, row.radio.address_type) for row in finder.look().nearby]


def test_one_address_on_wifi_and_bluetooth_is_two_radios(clock, hub, finder):
    hub.publish("observation", wifi(clock, -50))
    hub.publish("observation", bluetooth(clock, -70))
    assert sorted(rows(finder)) == [("bluetooth", ""), ("wifi", "")]
    finder.begin(Radio("bluetooth", "", TAG))
    clock.now += 1
    hub.publish("observation", wifi(clock, -30))
    look = finder.look()
    assert look.raw == -70 and [s.total for s in look.sources] == [1]
    finder.stop()
    finder.begin(Radio("wifi", "", TAG))
    hub.publish("observation", bluetooth(clock, -20))
    assert finder.look().raw == -30


def test_a_public_and_a_random_address_are_two_radios(clock, hub, finder):
    hub.publish("observation", bluetooth(clock, -50, type="public"))
    clock.now += 1
    hub.publish("observation", bluetooth(clock, -70, type="random"))
    assert rows(finder) == [("bluetooth", "random"), ("bluetooth", "public")]
    assert [row.radio.id for row in finder.look().nearby] == [
        f"bluetooth:random:{TAG}", f"bluetooth:public:{TAG}"]
    finder.begin(Radio("bluetooth", "public", TAG))
    clock.now += 1
    hub.publish("observation", bluetooth(clock, -30, type="random"))
    assert finder.look().raw == -50


def test_a_report_without_a_type_joins_the_row_heard_last(clock, hub, finder):
    hub.publish("observation", bluetooth(clock, type="public"))
    clock.now += 1
    hub.publish("observation", bluetooth(clock, type="random"))
    clock.now += 1
    hub.publish("observation", bluetooth(clock, -41))
    first, second = finder.look().nearby
    assert (first.radio.address_type, first.total, first.rssi) == ("random", 2, -41)
    assert (second.radio.address_type, second.total) == ("public", 1)


def test_a_stated_type_goes_to_the_row_that_had_none(clock, hub, finder):
    hub.publish("observation", bluetooth(clock))
    hub.publish("observation", bluetooth(clock, type="random"))
    row, = finder.look().nearby
    assert (row.radio, row.total) == (Radio("bluetooth", "random", TAG), 2)


def test_a_hunt_without_a_type_keeps_to_the_first_it_hears(clock, hub, finder):
    assert finder.begin(Radio("bluetooth", "", TAG)).state == "waiting"
    hub.publish("observation", bluetooth(clock, -60, type="random"))
    hub.publish("observation", bluetooth(clock, -30, type="public"))
    look = finder.look()
    assert (look.radio, look.raw) == (Radio("bluetooth", "random", TAG), -60)


def test_a_hunt_from_the_older_view_shows_in_both(clock, hub, finder):
    finder.start("aa:bb")
    look = finder.look()
    assert (look.state, look.radio) == ("waiting", Radio("", "", "AA:BB"))
    finder.start(TAG)
    hub.publish("observation", wifi(clock, -60))
    hub.publish("observation", bluetooth(clock, -30))
    look, old = finder.look(), finder.read()
    assert (look.radio.kind, look.raw, look.state) == ("wifi", -60, "live")
    assert (old["key"], old["address"], old["state"], old["rssi"]) == (TAG, TAG, "live", -60)


def test_begin_refuses_another_radio_and_returns_the_hunt_that_runs(clock, hub, finder):
    hub.publish("observation", bluetooth(clock, -60, type="random"))
    begun = finder.begin(Radio("bluetooth", "random", TAG))
    clock.now += 1
    assert finder.begin(Radio("bluetooth", "", TAG)).started == begun.started
    with pytest.raises(finder_module.Following) as refused:
        finder.begin(Radio("bluetooth", "", OTHER))
    assert refused.value.radio.address == TAG and finder.look().radio.address == TAG
    finder.stop()
    for radio in (Radio("bluetooth", "", "A4"), Radio("", "", TAG), Radio("wifi", "public", TAG)):
        with pytest.raises(ValueError):
            finder.begin(radio)
    assert finder.look().state == "idle"


def test_begin_takes_what_each_receiver_said_last(clock, hub, finder):
    hub.publish("observation", bluetooth(clock, -80, name="Tag", maker=76, source=SourceRef("board", "COM9")))
    clock.now += 11
    hub.publish("observation", bluetooth(clock, -60, type="random"))
    hub.publish("observation", bluetooth(clock, -50, type="random", source=SourceRef("qm_node", "aabbccddeeff")))
    clock.now += 1
    look = finder.begin(Radio("bluetooth", "random", TAG))
    assert {s.name: s.rssi for s in look.sources} == {"board:COM7": -60, "qm_node:aabbccddeeff": -50}
    assert (look.state, look.heard, look.name) == ("live", clock.now - 1, "Tag")
    assert look.level is not None and look.peak is not None


def test_the_hunt_never_moves_to_wifi_or_to_a_public_address(clock, hub, finder):
    finder.begin(Radio("bluetooth", "", TAG))
    hub.publish("observation", bluetooth(clock, type="random", name="Beacon", maker=76))
    clock.now += 7
    assert finder.look().state == "searching"
    for rssi in (-60, -59, -58):
        hub.publish("observation", bluetooth(clock, rssi, OTHER, "public", name="Beacon", maker=76))
        hub.publish("observation", wifi(clock, rssi, "A4:C1:38:0B:22:81", name="Beacon"))
    assert (finder.look().radio.address, finder.look().moves) == (TAG, 0)
    for rssi in (-60, -59):
        hub.publish("observation", bluetooth(clock, rssi, "A4:C1:38:0B:22:82", name="Beacon", maker=76))
    look = finder.look()
    assert (look.radio.address, look.moves) == (TAG, 0)
    assert {row.radio for row in look.candidates} == {
        Radio("bluetooth", "", "A4:C1:38:0B:22:82"), Radio("bluetooth", "public", OTHER)}


def test_five_hundred_devices_are_kept_and_the_rest_is_said(clock, hub, finder):
    for number in range(501):
        clock.now += 0.1
        hub.publish("observation", wifi(clock, address=f"02:00:00:00:{number // 256:02X}:{number % 256:02X}"))
    look = finder.look()
    assert len(look.nearby) == 500 and look.crowded
    assert look.nearby[0].radio.address == "02:00:00:00:01:F4"
    assert "02:00:00:00:00:00" not in {row.radio.address for row in look.nearby}
    clock.now += 61
    look = finder.look()
    assert not look.crowded and look.nearby == ()
    hub.publish("observation", wifi(clock))
    look = finder.look()
    assert not look.crowded and len(look.nearby) == 1


def test_reports_without_an_address_are_counted_for_a_minute(clock, hub, finder):
    finder.start("NONE")
    for _ in range(3):
        hub.publish("observation", bluetooth(clock, label="Scale"))
    clock.now += 30
    hub.publish("observation", bluetooth(clock, label="Scale"))
    look = finder.look()
    assert look.nearby == () and look.unaddressed == 4 and look.state == "waiting"
    clock.now += 31
    assert finder.look().unaddressed == 1
    clock.now += 31
    assert finder.look().unaddressed == 0


def test_the_rate_and_the_total_are_not_capped(clock, hub, finder):
    finder.begin(Radio("wifi", "", TAG))
    for _ in range(240):
        clock.now += 0.05
        hub.publish("observation", wifi(clock))
    source, = finder.look().sources
    assert source.total == 240 and source.rate == pytest.approx(20, abs=0.2) and source.leads


def test_the_scale_and_the_peak_act_without_a_new_reading(clock, hub, finder):
    finder.begin(Radio("wifi", "", TAG))
    for rssi in (-50, -60, -60, -60):
        clock.now += 0.5
        hub.publish("observation", wifi(clock, rssi))
    before = finder.look()
    for _ in range(3):
        finder.trim_scale(4)
    after = finder.look()
    assert after.level > before.level and after.trim == 12
    assert finder.read()["level"] == after.level
    trail, history = finder.read()["trail"], finder.read()["history"]
    reset = finder.mark_reset()
    assert reset.peak == reset.smoothed < before.peak
    assert (finder.read()["trail"], finder.read()["history"]) == (trail, history) and trail


def test_a_late_report_does_not_make_the_device_older(clock, hub, finder):
    finder.begin(Radio("wifi", "", TAG))
    hub.publish("observation", wifi(clock, -60))
    hub.publish("observation", wifi(clock, -70, source=BOARD, heard=clock.now - 4))
    assert finder.look().heard == clock.now and finder.read()["state"] == "live"


def test_a_late_report_of_one_receiver_does_not_replace_its_newer_one(clock, hub, finder):
    finder.begin(Radio("wifi", "", TAG))
    hub.publish("observation", wifi(clock, -60))
    hub.publish("observation", wifi(clock, -80, heard=clock.now - 4))
    look = finder.look()
    assert (look.state, look.heard, look.raw) == ("live", clock.now, -60)
    source, = look.sources
    assert (source.total, source.at, source.rssi) == (2, clock.now, -60)
    assert [row.at for row in look.history] == [clock.now - 4, clock.now]
    row, = look.nearby
    assert (row.total, row.at, row.heard, row.rssi) == (2, clock.now, clock.now, -60)
    finder.stop()
    assert finder.begin(Radio("wifi", "", TAG)).raw == -60


@pytest.mark.parametrize("age,state", [(0, "live"), (2.5, "live"), (2.6, "coasting"), (12, "coasting"), (12.1, "lost")])
def test_how_long_a_reading_keeps_the_meter(clock, hub, finder, age, state):
    finder.begin(Radio("wifi", "", TAG))
    hub.publish("observation", wifi(clock))
    clock.now += age
    assert finder.look().state == state


def test_the_last_reading_names_its_receiver_and_not_the_leading_one(clock, hub, finder):
    finder.begin(Radio("wifi", "", TAG))
    assert finder.look().raw_source is None
    for _ in range(3):
        hub.publish("observation", wifi(clock, -60))
    clock.now += 1
    hub.publish("observation", wifi(clock, -80, source=BOARD))
    look = finder.look()
    assert [source.name for source in look.sources if source.leads] == ["host_wifi:wlan0"]
    assert (look.raw, look.raw_source) == (-80, "board:COM7")


@pytest.fixture
def scan(clock, hub, monkeypatch):
    """The real Bluetooth scanner over a simulated radio, and a Finder that asks it for repeats."""
    ready = Event()

    class Radio_:
        def __init__(self, detection_callback):
            Radio_.detect = staticmethod(detection_callback)

        async def start(self):
            ready.set()

        async def stop(self):
            pass

    monkeypatch.setitem(sys.modules, "bleak", SimpleNamespace(BleakScanner=Radio_))
    scanner = ble_host.build(SimpleNamespace(hub=hub))
    finder = finder_module.Finder(hub, Position(), scanner.repeat_age)

    def begin():
        ready.clear()
        assert scanner.start()["ok"] and ready.wait(5)

    def hear(rssi=-60, address=TAG, type="random", name="Beacon"):
        Radio_.detect(SimpleNamespace(address=address, details={"props": {"AddressType": type}}),
                      SimpleNamespace(local_name=name, rssi=rssi, manufacturer_data={76: b"\x01"}))

    begin()
    yield SimpleNamespace(finder=finder, scanner=scanner, hear=hear, begin=begin)
    finder.close()
    scanner.close()


def still(clock, scan, seconds, **said):
    for _ in range(seconds):
        clock.now += 1
        scan.hear(**said)


def test_a_beacon_that_lies_still_stays_live(clock, scan):
    finder = scan.finder
    scan.hear()
    finder.begin(Radio("bluetooth", "random", TAG))
    still(clock, scan, 15)
    look = finder.look()
    assert (look.state, look.repeated, look.heard, look.raw, look.moves) == ("live", True, clock.now, -60, 0)
    source, = look.sources
    assert (source.total, source.rate, source.at, source.heard) == (1, 0, clock.now - 15, clock.now)
    assert len(finder.read()["history"]) == 1
    assert (finder.read()["state"], finder.read()["age_s"]) == ("live", 0)
    still(clock, scan, 60)
    row, = finder.look().nearby
    assert (row.at, row.heard, row.total) == (clock.now - 75, clock.now, 1)


def test_a_beacon_that_lay_still_for_a_minute_can_be_followed(clock, scan):
    scan.hear()
    still(clock, scan, 70)
    look = scan.finder.begin(Radio("bluetooth", "random", TAG))
    assert (look.state, look.repeated, look.raw, look.smoothed) == ("live", True, -60, -60)
    assert look.sources[0].leads


def test_a_still_beacon_is_not_left_for_one_like_it(clock, hub, scan):
    finder = scan.finder
    scan.hear()
    finder.begin(Radio("bluetooth", "random", TAG))
    still(clock, scan, 8)
    for rssi in (-50, -49, -48):
        hub.publish("observation", bluetooth(clock, rssi, OTHER, "random", name="Beacon", maker=76))
    assert (finder.look().radio.address, finder.look().moves) == (TAG, 0)


@pytest.mark.parametrize("radio", [Radio("wifi", "", TAG), Radio("bluetooth", "public", TAG)])
def test_a_scan_repeating_another_radio_with_the_address_does_not_keep_a_hunt_alive(clock, hub, scan, radio):
    finder = scan.finder
    finder.begin(radio)
    report = wifi if radio.kind == "wifi" else bluetooth
    said = {} if radio.kind == "wifi" else {"type": "public"}
    hub.publish("observation", report(clock, -60, source=BOARD, **said))
    still(clock, scan, 5, type="random")
    assert (finder.look().state, finder.look().repeated) == ("coasting", False)
    still(clock, scan, 10, type="random")
    assert finder.look().state == "lost"


def test_a_repeat_does_not_make_a_boards_reading_newer(clock, hub, scan):
    finder = scan.finder
    scan.hear()
    hub.publish("observation", bluetooth(clock, -70, type="random"))
    finder.begin(Radio("bluetooth", "random", TAG))
    still(clock, scan, 9)
    ages = {s.name: clock.now - s.heard for s in finder.look().sources}
    assert ages == {"host_ble:default": 0, "board:COM7": 9}


def test_a_scan_that_ends_does_not_forget_that_two_were_heard_together(clock, hub, scan):
    finder = scan.finder
    scan.hear()
    finder.begin(Radio("bluetooth", "random", TAG))
    still(clock, scan, 3)
    hub.publish("observation", bluetooth(clock, -50, OTHER, "random", name="Beacon", maker=76))
    still(clock, scan, 5)
    assert finder.look().repeated
    scan.scanner.stop()
    for rssi in (-51, -52):
        clock.now += 7
        hub.publish("observation", bluetooth(clock, rssi, OTHER, "random", name="Beacon", maker=76))
    assert (finder.look().radio.address, finder.look().moves) == (TAG, 0)


def test_the_end_of_a_scan_keeps_the_last_repeat_and_a_new_scan_ends_it(clock, scan):
    finder = scan.finder
    scan.hear()
    first = clock.now
    finder.begin(Radio("bluetooth", "random", TAG))
    still(clock, scan, 5)
    assert finder.look().state == "live"
    scan.scanner.stop()
    look = finder.look()
    assert (look.state, look.repeated, look.heard) == ("live", True, clock.now)
    clock.now += 3
    look = finder.look()
    assert (look.state, look.repeated, look.heard) == ("coasting", True, clock.now - 3)
    assert scan.scanner.repeat_age(TAG, first) == 3
    assert look.sources[0].heard == clock.now - 3
    scan.begin()
    assert scan.scanner.repeat_age(TAG, first) is None
    look = finder.look()
    assert (look.state, look.repeated, look.heard) == ("searching", False, clock.now - 8)


def test_a_scan_that_ended_unread_does_not_hand_the_hunt_to_one_like_it(clock, hub, scan):
    finder = scan.finder
    scan.hear()
    finder.begin(Radio("bluetooth", "random", TAG))
    still(clock, scan, 20)
    scan.scanner.stop()
    clock.now += 1
    for rssi in (-51, -52):
        hub.publish("observation", bluetooth(clock, rssi, OTHER, "random", name="Beacon", maker=76))
    look = finder.look()
    assert (look.radio.address, look.moves, look.state, look.heard) == (TAG, 0, "live", clock.now - 1)
    assert [row.radio.address for row in look.candidates] == [OTHER]


def test_a_scan_that_ended_unread_is_remembered_all_the_same(clock, scan):
    finder = scan.finder
    scan.hear()
    finder.begin(Radio("bluetooth", "random", TAG))
    still(clock, scan, 20)
    scan.scanner.stop()
    clock.now += 1
    look = finder.look()
    assert (look.state, look.heard) == ("live", clock.now - 1)
    clock.now += 12
    look = finder.look()
    assert (look.state, look.heard, look.smoothed) == ("searching", clock.now - 13, None)


def test_a_newer_reading_ends_the_repeat_of_the_older(clock, scan):
    scan.hear()
    first = clock.now
    still(clock, scan, 2)
    assert scan.scanner.repeat_age(TAG, first) == 0
    clock.now += 1
    assert scan.scanner.repeat_age(TAG, first) == 1
    scan.hear(rssi=-61)
    assert scan.scanner.repeat_age(TAG, first) is None
    assert scan.scanner.repeat_age(TAG, clock.now) == 0
    assert scan.scanner.repeat_age(OTHER, clock.now) is None


def test_the_build_takes_the_scanners_repeats_and_works_without_it():
    asked = []
    hub = FieldHub()
    services = {"position": Position(), "host_ble": SimpleNamespace(repeat_age=lambda *_: None)}
    ctx = SimpleNamespace(hub=hub, service=lambda name: asked.append(name) or services.get(name))
    finder = finder_module.build(ctx)
    assert asked == ["host_ble", "position"] and finder._repeats is services["host_ble"].repeat_age
    services.pop("host_ble")
    assert finder_module.build(ctx)._repeats is None
