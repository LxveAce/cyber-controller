import asyncio
import sys
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

import pytest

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
    assert [row.rssi for row in rows] == [-63, -62]
    row = rows[0]
    assert isinstance(row, Observation) and row.kind == "ble"
    assert (row.address, row.address_type) == ("AB:CD:EF:01:23:45", "random")
    assert (row.name, row.mfgr_id, row.source.family) == ("Meter", 0, "host_ble")
    assert scanner.status()["malformed"] == 1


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
