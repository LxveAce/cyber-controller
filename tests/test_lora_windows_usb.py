"""Windows' own record of a USB device, read here from made-up records only."""

import ctypes
import sys
from ctypes import wintypes
from types import ModuleType, SimpleNamespace

import pytest

from src.core.lora import radios, windows_usb

STICK = r"USB\VID_1A86&PID_5512\AB12"
PATH = "PCIROOT(0)#PCI(1400)#USBROOT(0)#USB(3)#USB(1)"


@pytest.mark.parametrize("path, chain", [
    (PATH, (3, 1)),
    ("PCIROOT(0)#PCI(1400)#USBROOT(1)#USB(12)", (12,)),
    ("PCIROOT(0)#PCI(1400)#USB(3)", None),
    ("PCIROOT(0)#PCI(1400)#USBROOT(0)", None),
    ("", None),
])
def test_the_port_chain_comes_after_the_root_hub(path, chain):
    assert windows_usb._chain(path) == chain


def test_a_serial_windows_made_up_is_no_serial():
    assert windows_usb._serial(STICK) == "AB12"
    assert windows_usb._serial(r"USB\VID_1A86&PID_5512\5&2C7F1A3&0&2") == ""


def test_only_the_asked_devices_with_a_place_are_described(monkeypatch):
    present = [
        (STICK, PATH, "MeshStick 1262"),
        (r"usb\vid_1a86&pid_5512\5&2c7f1a3&0&2", "USBROOT(0)#USB(2)", ""),
        (r"USB\VID_1A86&PID_5512\CD34", "", "No place"),
        (r"USB\VID_1A86&PID_7523\EF56", "USBROOT(0)#USB(4)", "A serial adapter"),
        (r"USB\VID_1A86&PID_5512&MI_00\1", "USBROOT(0)#USB(5)", "One part of a device"),
    ]
    asked = []
    monkeypatch.setattr(windows_usb, "_present", lambda name: asked.append(name) or iter(present))
    assert windows_usb.described(0x1A86, 0x5512) == [
        {"chain": (3, 1), "product": "MeshStick 1262", "serial": "AB12"},
        {"chain": (2,), "product": "", "serial": ""},
    ]
    assert asked == ["USB"]


def test_a_later_pyserial_without_a_declaration_is_a_read_failure(monkeypatch):
    name = "serial.tools.list_ports_windows"
    monkeypatch.setitem(sys.modules, name, ModuleType(name))
    with pytest.raises(OSError, match="pyserial"):
        windows_usb.described(0x1A86, 0x5512)


@pytest.fixture
def pyserial(monkeypatch):
    """pyserial's declarations over a made-up device tree. Nothing here calls Windows."""
    class Guid(ctypes.Structure):
        _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD),
                    ("d", wintypes.BYTE * 8)]

    class Info(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD)]

    name = "serial.tools.list_ports_windows"
    fake = ModuleType(name)
    fake.rows, fake.handle, fake.closed, fake.at = [], 77, [], 0
    fake.GUID, fake.SP_DEVINFO_DATA = Guid, Info
    fake.HDEVINFO, fake.PSP_DEVINFO_DATA = ctypes.c_void_p, ctypes.POINTER(Info)
    fake.DIGCF_PRESENT, fake.SPDRP_LOCATION_PATHS = 2, 35

    def class_devs(guid, enumerator, window, flags):
        assert (guid, enumerator, window, flags) == (None, "USB", None, 6)
        return fake.handle

    def enum(handle, index, info):
        # Windows refuses a record that does not give its own size.
        assert info._obj.cbSize == ctypes.sizeof(Info)
        fake.at = index
        return index < len(fake.rows)

    def instance_id(handle, info, buffer, size, needed):
        assert size == len(buffer)
        buffer.value = fake.rows[fake.at][0]
        return True

    def location(handle, info, prop, kind, buffer, size, needed):
        assert prop == 35 and size == ctypes.sizeof(buffer._obj)
        buffer._obj.value = fake.rows[fake.at][1]
        return True

    def reported(*given):
        handle, info, key, kind, buffer, size, needed, flags = given
        for declared, value in zip(reported.argtypes, given, strict=True):
            declared.from_param(value)
        assert bytes(key._obj).hex() == "7e940b54408bbc45a8a26a0b894cbda204000000"
        value = fake.rows[fake.at][2]
        if value is None:
            return False
        kind._obj.value, buffer._obj.value = value
        return True

    reported.argtypes = None
    fake.SetupDiGetClassDevs, fake.SetupDiEnumDeviceInfo = class_devs, enum
    fake.SetupDiGetDeviceInstanceId = instance_id
    fake.SetupDiGetDeviceRegistryProperty = location
    fake.SetupDiDestroyDeviceInfoList = fake.closed.append
    fake.setupapi = SimpleNamespace(SetupDiGetDevicePropertyW=reported)
    monkeypatch.setitem(sys.modules, name, fake)
    return fake


def test_the_device_tree_is_walked_and_closed(pyserial):
    pyserial.rows = [(STICK, PATH, (0x12, "MeshStick 1262")), ("USB\\ROOT", "", None),
                     (STICK, PATH, (0x07, "not text"))]
    assert list(windows_usb._present("USB")) == [
        (STICK, PATH, "MeshStick 1262"), ("USB\\ROOT", "", ""), (STICK, PATH, "")]
    assert pyserial.closed == [77]


def test_two_listings_at_once_share_one_binding(pyserial):
    pyserial.rows = [(STICK, PATH, (0x12, "MeshStick 1262"))] * 2
    first = windows_usb._present("USB")
    named = next(first)
    declared = pyserial.setupapi.SetupDiGetDevicePropertyW.argtypes
    assert list(windows_usb._present("USB")) == [named, named]
    assert list(first) == [named]
    assert pyserial.setupapi.SetupDiGetDevicePropertyW.argtypes is declared
    assert pyserial.closed == [77, 77]


def test_a_radio_is_listed_nameless_without_the_property_call(pyserial, monkeypatch):
    pyserial.rows = [(STICK, PATH, (0x12, "MeshStick 1262"))]
    pyserial.setupapi = SimpleNamespace()
    with pytest.raises(OSError, match="SetupDiGetDevicePropertyW"):
        windows_usb.described(0x1A86, 0x5512)
    assert pyserial.closed == []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(radios, "_names_failed", False)
    monkeypatch.setattr(radios, "_usb_devices", lambda: [
        SimpleNamespace(bus=2, address=7, port_numbers=(3, 1))])
    row, = radios.list_radios()
    assert (row["port"], row["product"], row["serial"]) == ("2-3.1", "", "")


def test_a_refused_device_tree_is_a_read_failure(pyserial, monkeypatch):
    monkeypatch.setattr(ctypes, "WinError", lambda: OSError("refused"), raising=False)
    pyserial.handle = ctypes.c_void_p(-1).value
    with pytest.raises(OSError, match="refused"):
        list(windows_usb._present("USB"))
    assert pyserial.closed == []
