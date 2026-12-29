import asyncio
import sys
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

import pytest

from src.core import self_update
from src.core.field.hub import FieldHub
from src.core.field.observation import Observation
from src.core.hostradio import ble_host


@pytest.fixture
def host(monkeypatch):
    class FakeScanner:
        callbacks = []
        stopped = []

        def __init__(self, detection_callback):
            self.detect = detection_callback

        async def start(self):
            self.callbacks.append(self.detect)

        async def stop(self):
            self.stopped.append(self.detect)

    monkeypatch.setitem(sys.modules, "bleak", SimpleNamespace(BleakScanner=FakeScanner))
    hub = FieldHub()
    scanner = ble_host.build(SimpleNamespace(hub=hub))
    try:
        yield scanner, FakeScanner, hub
    finally:
        scanner.close()


def test_advertisements_reach_the_hub_once_per_reading(host, monkeypatch):
    scanner, fake, hub = host
    rows = []
    hub.subscribe("observation", rows.append)
    device = SimpleNamespace(
        address="ab:cd:ef:01:23:45", details={"props": {"AddressType": "random"}},
    )
    adv = SimpleNamespace(local_name="Meter", rssi=-63, manufacturer_data={0: b"data"})
    sent = Event()

    async def advertise(self):
        self.callbacks.append(self.detect)
        self.detect(SimpleNamespace(address="bad"), adv)
        self.detect(device, adv)
        self.detect(device, adv)
        adv.manufacturer_data[0] = b"new"
        self.detect(device, adv)
        adv.rssi = -62
        self.detect(device, adv)
        sent.set()

    monkeypatch.setattr(fake, "start", advertise)
    assert scanner.start()["ok"]
    assert sent.wait(2)
    assert scanner.start()["ok"]
    scanner.stop()
    assert len(fake.callbacks) == 1 and fake.stopped == fake.callbacks
    adv.rssi = -60
    fake.callbacks[0](device, adv)
    assert [row.rssi for row in rows] == [-63, -63, -62]
    assert rows[0].advertisement_hex == "07ff00006461746106094d65746572"
    assert rows[1].advertisement_hex == "06ff00006e657706094d65746572"
    row = rows[0]
    assert isinstance(row, Observation) and row.kind == "ble"
    assert (row.address, row.address_type) == ("AB:CD:EF:01:23:45", "random")
    assert (row.name, row.mfgr_id, row.source.family) == ("Meter", 0, "host_ble")
    assert scanner.status()["malformed"] == 1


def test_raw_payload_takes_priority_and_ends_at_a_complete_structure():
    device = SimpleNamespace(address="11:22:33:44:55:66", name="Cached")
    data = SimpleNamespace(rssi=-42)
    assert ble_host._observation(device, data).advertisement_hex is None

    prefix = bytes.fromhex("fdff3412") + bytes(250)
    data.local_name = "A"
    data.platform_data = (prefix + b"\x02\x09A",)
    assert ble_host._observation(device, data).advertisement_hex == prefix.hex()

    record = SimpleNamespace(getBytes=lambda: bytes.fromhex("0201060509"))
    data.platform_data = (SimpleNamespace(getScanRecord=lambda: record),)
    assert ble_host._observation(device, data).advertisement_hex == "020106"

    data.platform_data = ()
    data.manufacturer_data = {0x1234: bytes(251)}
    assert ble_host._observation(device, data).advertisement_hex == "feff3412" + "00" * 251


def test_windows_sections_keep_platform_order_and_unknown_types():
    advertisement = SimpleNamespace(data_sections=[
        SimpleNamespace(data_type=0xFE, data=b"\x01\x02"),
        SimpleNamespace(data_type=0x01, data=b"\x06"),
    ])
    pair = SimpleNamespace(adv=SimpleNamespace(advertisement=advertisement), scan=None)
    data = SimpleNamespace(platform_data=(object(), pair), local_name="Cached", rssi=-55)
    device = SimpleNamespace(address="11:22:33:44:55:66")
    assert ble_host._observation(device, data).advertisement_hex == "03fe0102020106"


def test_rebuilt_payload_orders_complete_structures_and_uses_little_endian_ids():
    device = SimpleNamespace(address="11:22:33:44:55:66")
    custom = "00112233-4455-6677-8899-aabbccddeeff"
    battery = "0000180f-0000-1000-8000-00805f9b34fb"
    data = SimpleNamespace(
        rssi=-42, local_name="é", manufacturer_data={0x1234: b"A", 1: b"B"},
        service_data={custom: b"C", "12345678": b"D", battery: b"E", "180d": b"F"},
        service_uuids=[custom, battery, "12345678", "180d"],
    )
    assert ble_host._observation(device, data).advertisement_hex == (
        "04ff010042"
        "04ff341241"
        "04160d1846"
        "04160f1845"
        "06207856341244"
        "1221ffeeddccbbaa9988776655443322110043"
        "05030d180f18"
        "050578563412"
        "1107ffeeddccbbaa99887766554433221100"
        "0309c3a9"
    )


@pytest.mark.parametrize("startup_stalls", [False, True])
def test_stalled_scanner_restarts_only_three_times(host, monkeypatch, startup_stalls):
    scanner, fake, _ = host
    if startup_stalls:
        async def stall(self):
            self.callbacks.append(self.detect)
            await asyncio.Event().wait()

        monkeypatch.setattr(fake, "start", stall)
        monkeypatch.setattr(ble_host, "_START_SECONDS", 0.01)
    else:
        monkeypatch.setattr(ble_host, "_QUIET_SECONDS", 0.01)
    scanner.start()
    deadline = monotonic() + 2
    while monotonic() < deadline:
        state = scanner.status()
        if not state["running"] and state["reason"]:
            break
        sleep(0.01)
    assert not state["running"] and state["reason"]
    assert state["restarts"] == 3
    assert len(fake.callbacks) == 4 and fake.stopped == fake.callbacks


def test_cancel_during_startup(host, monkeypatch):
    scanner, fake, _ = host
    entered, exited = Event(), Event()

    async def wait_for_adapter(self):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            exited.set()

    monkeypatch.setattr(fake, "start", wait_for_adapter)
    scanner.start()
    assert entered.wait(2)
    scanner.cancel_all()
    scanner.close()
    assert exited.is_set() and not scanner.status()["running"]


def test_missing_bleak_is_reported(host, monkeypatch):
    scanner, *_ = host
    monkeypatch.setitem(sys.modules, "bleak", None)
    available, reason = scanner.available()
    assert not available and "bleak" in reason.lower()
    assert not scanner.start()["ok"]
    assert not scanner.status()["running"]


@pytest.mark.parametrize("platform, kind, said", [
    ("win32", "onedir", "Bluetooth LE is not installed here. Run Setup again and tick Bluetooth LE."),
    ("win32", "onefile", "Host Bluetooth LE needs the optional bleak package."),
    ("win32", "source", "Host Bluetooth LE needs the optional bleak package."),
    ("linux", "onedir", "Host Bluetooth LE needs the optional bleak package."),
])
def test_missing_bleak_points_to_setup_only_in_a_copy_setup_installed(host, monkeypatch, platform,
                                                                      kind, said):
    scanner, *_ = host
    monkeypatch.setitem(sys.modules, "bleak", None)
    monkeypatch.setattr(self_update, "installed_kind", lambda: kind)
    with monkeypatch.context() as system:
        system.setattr(sys, "platform", platform)
        assert scanner.available() == (False, said)
        assert scanner.status()["reason"] == said


def test_a_scan_that_has_not_stopped_says_so_until_its_thread_ends(host, monkeypatch):
    scanner, fake, _ = host
    started, held, free = Event(), Event(), Event()

    async def start(self):
        started.set()

    async def hold(self):
        held.set()
        while not free.is_set():
            await asyncio.sleep(0.001)

    monkeypatch.setattr(fake, "start", start)
    monkeypatch.setattr(fake, "stop", hold)
    assert scanner.unstopped() == ""
    scanner.start()
    try:
        assert started.wait(2) and scanner.unstopped() == ""
        scanner.cancel_all()
        assert held.wait(2)
        assert [scanner.unstopped(), scanner.unstopped()] == ["Bluetooth LE is still stopping."] * 2
        assert scanner.status()["running"]
    finally:
        free.set()
    assert scanner.stop()["ok"]
    assert scanner.unstopped() == ""


def test_an_adapter_that_was_not_released_is_told_after_every_stop(host, monkeypatch):
    scanner, fake, _ = host
    started = Event()

    async def start(self):
        started.set()

    async def refuse(self):
        raise OSError("adapter is gone")

    monkeypatch.setattr(fake, "start", start)
    monkeypatch.setattr(fake, "stop", refuse)
    scanner.start()
    assert started.wait(2)
    for _ in range(2):
        assert not scanner.stop()["ok"]
        assert scanner.unstopped() == scanner.status()["reason"]
        assert "release was not confirmed" in scanner.unstopped()
