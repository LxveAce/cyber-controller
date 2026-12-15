from pathlib import Path
import sys
from threading import Event
from types import ModuleType

import pytest

from src.core.lora import radios
from src.core.lora.ch341 import Ch341Bridge, RadioTransportError
from src.core.lora.sx1262 import Sx1262


class UsbDevice:
    def __init__(self):
        self.writes = []

    def write(self, endpoint, data, timeout):
        self.writes.append((endpoint, bytes(data)))
        return len(data)

    def read(self, endpoint, count, timeout):
        return bytes(count)


def test_bridge_chunks_spi_and_restores_chip_select():
    usb = UsbDevice()
    bridge = Ch341Bridge(usb)
    assert bridge.spi(bytes(range(32))) == bytes(32)
    spi_parts = [data for _, data in usb.writes if data.startswith(b"\xa8")]
    assert len(spi_parts) == 2
    assert len(spi_parts[0]) == 32
    assert spi_parts[1] == b"\xa8\xf8"
    assert usb.writes[-1][1][1] & 1


def test_bridge_rejects_short_usb_write_and_restores_chip_select():
    class ShortUsb(UsbDevice):
        def write(self, endpoint, data, timeout):
            self.writes.append((endpoint, bytes(data)))
            return len(data) - 1 if data.startswith(b"\xa8") else len(data)

    usb = ShortUsb()
    with pytest.raises(RadioTransportError, match="short USB write"):
        Ch341Bridge(usb).spi(b"\x01")
    assert usb.writes[-1][1][1] & 1


class Bridge:
    def __init__(self):
        self.requests = []
        self.registers = {0x0736: b"\x00", 0x08D8: b"\x00"}
        self.rx = []
        self.closed = False

    def reset(self):
        pass

    def wait_ready(self):
        pass

    def receive_enable(self, enabled):
        self.rx.append(enabled)

    def dio1(self):
        return True

    def close(self):
        self.closed = True

    def spi(self, data):
        self.requests.append(data)
        answer = bytearray(len(data))
        op = data[0]
        if op == 0x11:
            answer[-1] = 1
        elif op == 0x0D:
            self.registers[int.from_bytes(data[1:3], "big")] = data[3:]
        elif op == 0x1D:
            value = self.registers[int.from_bytes(data[1:3], "big")]
            answer[len(answer) - len(value):] = value
        elif op == 0x12:
            answer[-2:] = b"\x00\x01" if any(request[0] == 0x83 for request in self.requests) else b"\x00\x02"
        elif op == 0x13:
            answer[-2:] = b"\x03\x00"
        elif op == 0x1E:
            answer[-3:] = b"abc"
        elif op == 0x14:
            answer[-3:] = bytes((120, 0xFC, 0))
        return bytes(answer)


def test_radio_configures_receive_and_restores_it_after_transmit():
    bridge = Bridge()
    radio = Sx1262(bridge)
    radio.configure(906_875_000, 11, 250_000, 5, 0x2B, 16)
    assert bridge.registers[0x0740] == b"\x24\xb4"
    assert [request[0] for request in bridge.requests[-3:]] == [0x08, 0x02, 0x82]
    frame = radio.receive(0)
    assert (frame.payload, frame.rssi_dbm, frame.snr_db) == (b"abc", -60, -1)
    assert radio.counters()["received"] == 1
    assert radio.transmit(b"hello", 10, 0.1) == {"sent": True, "left": True}
    assert b"\x08\x02\x01\x02\x01\x00\x00\x00\x00" in bridge.requests
    assert bridge.rx[-1]
    assert bridge.requests[-1][:4] == b"\x82\xff\xff\xff"
    radio.close()
    assert bridge.closed


def test_radio_rejects_power_above_stick_limit():
    radio = Sx1262(Bridge(), max_dbm=10)
    radio.configure(906_875_000, 11, 250_000, 5, 0x2B, 16)
    with pytest.raises(ValueError, match="invalid transmit settings"):
        radio.transmit(b"hello", 11, 0.1)
    radio.close()


def test_radio_cancels_before_transmission():
    bridge = Bridge()
    radio = Sx1262(bridge)
    radio.configure(906_875_000, 11, 250_000, 5, 0x2B, 16)
    cancel = Event()
    cancel.set()
    assert radio.transmit(b"hello", 10, 0.1, cancel=cancel) == {
        "sent": False, "left": False, "reason": "stopped"}
    assert all(request[0] != 0x83 for request in bridge.requests)
    assert bridge.rx[-1]
    radio.close()


def test_radio_cancels_running_transmission(monkeypatch):
    bridge = Bridge()
    radio = Sx1262(bridge)
    radio.configure(906_875_000, 11, 250_000, 5, 0x2B, 16)
    cancel = Event()
    original_spi = bridge.spi

    def spi(data):
        answer = original_spi(data)
        if data[0] == 0x83:
            cancel.set()
        return answer

    monkeypatch.setattr(bridge, "spi", spi)
    monkeypatch.setattr(bridge, "dio1", lambda: False)
    assert radio.transmit(b"hello", 10, 1, cancel=cancel) == {
        "sent": False, "left": True, "reason": "stopped"}
    assert bridge.requests[-1][:4] == b"\x82\xff\xff\xff"
    assert bridge.rx[-1]
    assert radio.counters()["transmitted"] == 0
    radio.close()


def test_discovery_uses_numeric_address_and_product_profile(tmp_path, monkeypatch):
    root = tmp_path / "1-2"
    root.mkdir()
    values = {"idVendor": "1a86", "idProduct": "5512", "busnum": "1", "devnum": "3",
              "product": "meshstick 1262", "serial": "abcd"}
    for name, value in values.items():
        (root / name).write_text(value, encoding="utf-8")
    monkeypatch.setattr(radios, "_SYSFS", Path(tmp_path))
    assert radios.list_radios() == [{"port": "1-2", "bus": 1, "address": 3,
                                     "product": "MESHSTICK 1262", "serial": "abcd",
                                     "kind": "meshstick_1262"}]
    values["devnum"] = "x"
    (root / "devnum").write_text("x", encoding="utf-8")
    assert radios.list_radios() == []


def test_open_releases_claim_and_reattaches_driver(monkeypatch):
    info = {"port": "1-2", "bus": 1, "address": 3, "kind": "meshstick_1262"}
    monkeypatch.setattr(radios, "list_radios", lambda: [info])
    device = UsbDevice()
    device.bus, device.address = 1, 3
    events = []
    device.is_kernel_driver_active = lambda interface: True
    device.detach_kernel_driver = lambda interface: events.append("detach")
    device.attach_kernel_driver = lambda interface: events.append("attach")
    device.set_configuration = lambda: events.append("configure")
    package = ModuleType("usb")
    core = ModuleType("usb.core")
    util = ModuleType("usb.util")
    core.USBError = OSError
    core.find = lambda **kwargs: [device]
    util.claim_interface = lambda dev, interface: events.append("claim interface")
    util.release_interface = lambda dev, interface: events.append("release interface")
    util.dispose_resources = lambda dev: events.append("dispose")
    package.core, package.util = core, util
    for name, module in (("usb", package), ("usb.core", core), ("usb.util", util)):
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(radios, "Sx1262", lambda bridge, max_dbm: bridge)

    class Owner:
        def claim(self, receiver_id, job_id):
            events.append("claim owner")
            return object()

        def release(self, claim):
            events.append("release owner")

    radio = radios.open_radio(info, Owner())
    radio.close()
    assert events == ["claim owner", "detach", "configure", "claim interface",
                      "release interface", "attach", "dispose", "release owner"]
