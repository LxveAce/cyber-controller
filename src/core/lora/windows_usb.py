"""What Windows' device tree already holds for each USB device, read with no device opened."""

import ctypes as ct
import re
from collections.abc import Iterator
from ctypes import wintypes

_ALL_CLASSES = 4
_STRING = 0x12


def described(vendor: int, product: int) -> list[dict]:
    """Port chain, product and serial of each present device with these ids."""
    prefix = f"USB\\VID_{vendor:04X}&PID_{product:04X}\\"
    found = []
    for instance_id, location, name in _present("USB"):
        chain = _chain(location)
        if instance_id.upper().startswith(prefix) and chain:
            found.append({"chain": chain, "product": name, "serial": _serial(instance_id)})
    return found


def _chain(location_path: str) -> tuple[int, ...] | None:
    _, root, below = location_path.partition("USBROOT(")
    ports = re.findall(r"#USB\((\d+)\)", below) if root else []
    return tuple(map(int, ports)) or None


def _serial(instance_id: str) -> str:
    # Windows writes an id with "&" for a device that gave no serial.
    last = instance_id.rpartition("\\")[2]
    return last if re.fullmatch(r"\w+", last) else ""


def _present(enumerator: str) -> Iterator[tuple[str, str, str]]:
    """Instance id, first location path and bus-reported description of each present device."""
    try:
        from serial.tools.list_ports_windows import (
            DIGCF_PRESENT,
            GUID,
            HDEVINFO,
            PSP_DEVINFO_DATA,
            SP_DEVINFO_DATA,
            SPDRP_LOCATION_PATHS,
            SetupDiDestroyDeviceInfoList,
            SetupDiEnumDeviceInfo,
            SetupDiGetClassDevs,
            SetupDiGetDeviceInstanceId,
            SetupDiGetDeviceRegistryProperty,
            setupapi,
        )
    except ImportError as exc:
        raise OSError("pyserial does not give the Windows device calls") from exc

    class PropertyKey(ct.Structure):
        _fields_ = [("fmtid", GUID), ("pid", wintypes.ULONG)]

    get_property = setupapi.SetupDiGetDevicePropertyW
    get_property.argtypes = [HDEVINFO, PSP_DEVINFO_DATA, ct.POINTER(PropertyKey),
                             ct.POINTER(wintypes.ULONG), ct.c_void_p, wintypes.DWORD,
                             ct.POINTER(wintypes.DWORD), wintypes.DWORD]
    get_property.restype = wintypes.BOOL
    # DEVPKEY_Device_BusReportedDeviceDesc
    reported = PropertyKey(GUID(0x540B947E, 0x8B40, 0x45BC, (wintypes.BYTE * 8)(
        0xA8, 0xA2, 0x6A, 0x0B, 0x89, 0x4C, 0xBD, 0xA2)), 4)

    devices = SetupDiGetClassDevs(None, enumerator, None, DIGCF_PRESENT | _ALL_CLASSES)
    # A failure is -1 here, and pyserial's own check looks for 0.
    if devices in (None, ct.c_void_p(-1).value):
        raise ct.WinError()
    try:
        info = SP_DEVINFO_DATA()
        info.cbSize = ct.sizeof(info)
        index = 0
        while SetupDiEnumDeviceInfo(devices, index, ct.byref(info)):
            index += 1
            instance, location, name = (ct.create_unicode_buffer(2048) for _ in range(3))
            kind = wintypes.ULONG()
            has_id = SetupDiGetDeviceInstanceId(devices, ct.byref(info), instance,
                                                len(instance), None)
            has_path = SetupDiGetDeviceRegistryProperty(
                devices, ct.byref(info), SPDRP_LOCATION_PATHS, None, ct.byref(location),
                ct.sizeof(location), None)
            has_name = get_property(devices, ct.byref(info), ct.byref(reported), ct.byref(kind),
                                    ct.byref(name), ct.sizeof(name), None, 0)
            yield (instance.value if has_id else "", location.value if has_path else "",
                   name.value if has_name and kind.value == _STRING else "")
    finally:
        SetupDiDestroyDeviceInfoList(devices)
