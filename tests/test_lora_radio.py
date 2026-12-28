import logging
import sys
from pathlib import Path
from threading import Event
from types import ModuleType

import pytest

from src.core.lora import radios, windows_usb
from src.core.lora.ch341 import Ch341Bridge, RadioTransportError
from src.core.lora.sx1262 import Sx1262

# Read before the suite's guard puts an empty bus in its place for each test.
_ASK_PYUSB = radios._usb_devices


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


class NoBackendError(ValueError):
    """PyUSB's own is a ValueError too."""


@pytest.fixture
def pyusb(monkeypatch):
    """A PyUSB that sees the devices in ``bus`` and keeps what was done in ``events``."""
    package, core, util = ModuleType("usb"), ModuleType("usb.core"), ModuleType("usb.util")
    package.core, package.util = core, util
    package.bus, package.events = [], []
    core.USBError, core.NoBackendError = OSError, NoBackendError

    def find(**kwargs):
        assert kwargs == {"find_all": True, "idVendor": 0x1A86, "idProduct": 0x5512}
        package.events.append("find")
        return iter(package.bus)

    core.find = find
    util.claim_interface = lambda dev, interface: package.events.append("claim interface")
    util.release_interface = lambda dev, interface: package.events.append("release interface")
    util.dispose_resources = lambda dev: package.events.append("dispose")
    for name, module in (("usb", package), ("usb.core", core), ("usb.util", util)):
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(radios, "_usb_devices", _ASK_PYUSB)
    monkeypatch.setattr(radios, "_library_fault", "")
    monkeypatch.setattr(radios, "_names_failed", False)
    return package


@pytest.fixture
def windows(pyusb, monkeypatch):
    """The same on Windows, whose device tree holds the records in ``described``."""
    pyusb.described = []
    monkeypatch.setattr(sys, "platform", "win32")

    def described(vendor, product):
        assert (vendor, product) == (0x1A86, 0x5512)
        return pyusb.described

    monkeypatch.setattr(windows_usb, "described", described)
    yield pyusb
    assert set(pyusb.events) <= {"find"}, "the listing touched a device"


class NoPyUsb:
    """Answers for PyUSB as Python does where it is not installed."""

    def find_spec(self, name, path, target=None):
        if name == "usb":
            raise ModuleNotFoundError("No module named 'usb'", name="usb")


class Listed:
    """A device that fails the test when anything but its place on the bus is asked."""

    def __init__(self, bus, address, chain):
        self.bus, self.address, self.port_numbers = bus, address, chain

    def __getattr__(self, name):
        pytest.fail(f"the listing touched the device: {name}")


def record(chain, product="MeshStick 1262", serial="AB12"):
    return {"chain": chain, "product": product, "serial": serial}


def sysfs_radio(folder):
    root = folder / "1-2"
    root.mkdir()
    values = {"idVendor": "1a86", "idProduct": "5512", "busnum": "1", "devnum": "3",
              "product": "meshstick 1262", "serial": "abcd"}
    for name, value in values.items():
        (root / name).write_text(value, encoding="utf-8")
    return root


def test_discovery_uses_numeric_address_and_product_profile(tmp_path, monkeypatch):
    root = sysfs_radio(tmp_path)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(radios, "_SYSFS", Path(tmp_path))
    assert radios.list_radios() == [{"port": "1-2", "bus": 1, "address": 3,
                                     "product": "MESHSTICK 1262", "serial": "abcd",
                                     "kind": "meshstick_1262"}]
    (root / "devnum").write_text("x", encoding="utf-8")
    assert radios.list_radios() == []


def test_the_system_picks_the_lister(tmp_path, monkeypatch, windows):
    sysfs_radio(tmp_path)
    monkeypatch.setattr(radios, "_SYSFS", Path(tmp_path))
    assert radios.list_radios() == [] and windows.events == ["find"]
    monkeypatch.setattr(sys, "platform", "darwin")
    assert radios.list_radios() == [] and windows.events == ["find"]


def test_windows_lists_a_radio_by_its_own_name_without_touching_it(windows):
    windows.bus = [Listed(2, 7, (3, 1))]
    windows.described = [record((3, 1))]
    assert radios.list_radios() == [{"port": "2-3.1", "bus": 2, "address": 7,
                                     "product": "MESHSTICK 1262", "serial": "AB12",
                                     "kind": "meshstick_1262"}]
    windows.described = [record((3, 1), "m" * 70, "s" * 40)]
    row, = radios.list_radios()
    assert (row["product"], row["serial"]) == ("M" * 64, "s" * 32)


def test_windows_rows_are_sorted_and_a_radio_without_a_port_is_kept(windows):
    windows.bus = [Listed(2, 7, (3, 1)), Listed(1, 9, None), Listed(2, 5, (1,))]
    windows.described = [record((3, 1))]
    rows = radios.list_radios()
    assert [row["port"] for row in rows] == ["1-0.9", "2-1", "2-3.1"]
    assert [row["product"] for row in rows] == ["", "", "MESHSTICK 1262"]
    windows.bus.append(Listed(None, None, (4,)))
    assert radios.list_radios() == rows


def test_bus_ten_is_listed_after_bus_two(windows):
    windows.bus = [Listed(10, 1, (1,)), Listed(2, 1, (1, 2))]
    assert [row["port"] for row in radios.list_radios()] == ["2-1.2", "10-1"]


def test_a_name_that_grows_in_capitals_is_clipped(windows):
    windows.bus = [Listed(2, 7, (3, 1))]
    windows.described = [record((3, 1), "\u00df" * 64)]
    assert radios.list_radios()[0]["product"] == "S" * 64


def test_an_uncertain_name_is_left_blank(windows, monkeypatch, caplog):
    windows.bus = [Listed(1, 4, (3,)), Listed(2, 7, (3,))]
    windows.described = [record((3,))]
    blank = [("1-3", "", "", "generic"), ("2-3", "", "", "generic")]

    def names():
        return [(r["port"], r["product"], r["serial"], r["kind"]) for r in radios.list_radios()]

    assert names() == blank
    del windows.bus[1]
    windows.described.append(record((3,), "MESHTOAD"))
    assert names() == blank[:1]
    assert not caplog.records

    def unreadable(vendor, product):
        raise OSError("the device tree could not be read")

    monkeypatch.setattr(windows_usb, "described", unreadable)
    with caplog.at_level(logging.WARNING):
        assert [names() for _ in range(3)] == [blank[:1]] * 3
    entry, = caplog.records
    assert "the device tree could not be read" in entry.getMessage()
    assert set(windows.events) == {"find"}


def test_a_missing_library_lists_nothing_and_is_remembered(windows, monkeypatch):
    with monkeypatch.context() as absent:
        for name in ("usb", "usb.core", "usb.util"):
            absent.delitem(sys.modules, name)
        absent.setattr(sys, "meta_path", [NoPyUsb(), *sys.meta_path])
        assert radios.list_radios() == [] and not radios.library_fault()
    asked = []

    def find(**kwargs):
        asked.append(kwargs)
        raise NoBackendError("No backend available")

    windows.core.find = find
    assert radios.list_radios() == [] and radios.library_fault() == "backend"
    assert radios.list_radios() == [] and len(asked) == 1


@pytest.mark.parametrize("part", ["usb.core", "usb.util"])
def test_a_library_that_does_not_load_is_told_from_an_absent_one(windows, monkeypatch, part):
    with monkeypatch.context() as damaged:
        damaged.setitem(sys.modules, part, None)
        assert radios.list_radios() == [] and radios.library_fault() == "broken"
    assert radios.list_radios() == [] and not radios.library_fault()


def test_a_failed_enumeration_reaches_the_caller(windows):
    def find(**kwargs):
        raise OSError("enumeration failed")

    windows.core.find = find
    with pytest.raises(OSError, match="enumeration failed"):
        radios.list_radios()


INFO = {"port": "1-2", "bus": 1, "address": 3, "product": "MESHSTICK 1262", "serial": "",
        "kind": "meshstick_1262"}
OPENED = ["claim owner", "find", "configure", "claim interface",
          "release interface", "dispose", "release owner"]


class Owner:
    def __init__(self, events):
        self.events = events

    def claim(self, receiver_id, job_id):
        assert (receiver_id, job_id) == ("lora-usb:1-2", "lora-listener")
        self.events.append("claim owner")
        return object()

    def release(self, claim):
        self.events.append("release owner")


def no_driver_call(*_):
    raise NotImplementedError("Operation not supported or unimplemented on this platform")


@pytest.fixture
def plugged(pyusb, monkeypatch):
    """One radio on the bus, opened by its row; the bridge stands in for the radio."""
    device = UsbDevice()
    device.bus, device.address = 1, 3
    device.is_kernel_driver_active = lambda interface: False
    device.set_configuration = lambda: pyusb.events.append("configure")
    pyusb.bus, pyusb.device, pyusb.info, pyusb.limits = [device], device, dict(INFO), []
    monkeypatch.setattr(radios, "list_radios", lambda: [pyusb.info])

    def radio(bridge, max_dbm):
        pyusb.limits.append(max_dbm)
        return bridge

    monkeypatch.setattr(radios, "Sx1262", radio)
    pyusb.open = lambda: radios.open_radio(pyusb.info, Owner(pyusb.events))
    return pyusb


def test_open_releases_claim_and_reattaches_driver(plugged):
    events, device = plugged.events, plugged.device
    device.is_kernel_driver_active = lambda interface: True
    device.detach_kernel_driver = lambda interface: events.append("detach")
    device.attach_kernel_driver = lambda interface: events.append("attach")
    plugged.open().close()
    assert events == ["claim owner", "find", "detach", "configure", "claim interface",
                      "release interface", "attach", "dispose", "release owner"]


def test_a_system_without_kernel_driver_calls_opens_the_radio(plugged):
    plugged.device.is_kernel_driver_active = no_driver_call
    plugged.open().close()
    assert plugged.events == OPENED


@pytest.mark.parametrize("step", ["configure", "claim"])
def test_a_radio_without_a_usable_driver_says_so_and_is_released(plugged, step):
    if step == "configure":
        plugged.device.set_configuration = no_driver_call
    else:
        plugged.util.claim_interface = no_driver_call
    with pytest.raises(radios.RadioOpenError) as failed:
        plugged.open()
    assert failed.value.reason == "driver"
    assert plugged.events[-2:] == ["dispose", "release owner"]


def test_an_open_without_libusb_says_so_and_releases_the_owner(plugged):
    def find(**kwargs):
        raise NoBackendError("No backend available")

    plugged.core.find = find
    with pytest.raises(radios.RadioOpenError) as failed:
        plugged.open()
    assert failed.value.reason == "backend" and radios.library_fault() == "backend"
    assert plugged.events == ["claim owner", "release owner"]


def test_an_adapter_that_is_no_radio_is_not_told_as_absent(plugged, monkeypatch):
    plugged.info.update(product="USB UART-LPT", kind="generic")
    monkeypatch.setattr(Ch341Bridge, "probe", lambda self: False)
    with pytest.raises(radios.RadioOpenError) as failed:
        plugged.open()
    assert failed.value.reason == "unsupported"
    assert plugged.events == OPENED


def test_a_nameless_radio_is_named_by_its_open_handle(plugged):
    plugged.info.update(product="", kind="generic")
    plugged.device.iProduct = 2

    def name(device, index):
        assert (device, index) == (plugged.device, 2)
        assert plugged.events[-1] == "claim interface"
        return "MeshStick"

    plugged.util.get_string = name
    bridge = plugged.open()
    assert bridge._rx_enable is False and plugged.limits == [22]
    bridge.close()


@pytest.mark.parametrize("answer", [None, OSError("pipe"), ValueError("no langid"),
                                    NotImplementedError()])
def test_a_radio_that_gives_no_name_opens_as_a_generic_one(plugged, monkeypatch, answer):
    plugged.info.update(product="", kind="generic")
    plugged.device.iProduct = 2

    def name(device, index):
        if answer is not None:
            raise answer

    probed = []
    plugged.util.get_string = name
    monkeypatch.setattr(Ch341Bridge, "probe", lambda self: probed.append(1) or True)
    bridge = plugged.open()
    assert bridge._rx_enable is True and plugged.limits == [10] and probed == [1]
    bridge.close()
