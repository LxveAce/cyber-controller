"""Discovery and exclusive opening of USB LoRa radios."""

import logging
import sys
from collections import Counter
from pathlib import Path

from .ch341 import Ch341Bridge
from .sx1262 import Sx1262

logger = logging.getLogger(__name__)

_VENDOR, _PRODUCT = 0x1A86, 0x5512
_SYSFS = Path("/sys/bus/usb/devices")
_library_fault = ""
_names_failed = False


class RadioOpenError(RuntimeError):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _field(path, name):
    try:
        return (path / name).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return ""


def _kind(product):
    if product.startswith("MESHSTICK 1262"):
        return "meshstick_1262"
    if product.startswith("MESHSTICK"):
        return "meshstick_v1"
    if product.startswith("MESHTOAD"):
        return "meshtoad"
    return "generic"


def _row(port, bus, address, product, serial):
    product = product.strip().upper()[:64]
    return {"port": port, "bus": bus, "address": address, "product": product,
            "serial": serial.strip()[:32], "kind": _kind(product)}


def list_radios() -> list[dict]:
    """The CH341 radios plugged in. No device is opened: a listening radio has one opener."""
    if sys.platform == "win32":
        return _from_libusb()
    if sys.platform.startswith("linux"):
        return _from_sysfs()
    return []


def _from_sysfs():
    if not _SYSFS.is_dir():
        return []
    found = []
    for path in sorted(_SYSFS.iterdir(), key=lambda item: item.name):
        if ":" in path.name or _field(path, "idVendor").lower() != f"{_VENDOR:04x}":
            continue
        if _field(path, "idProduct").lower() != f"{_PRODUCT:04x}":
            continue
        bus, address = _field(path, "busnum"), _field(path, "devnum")
        if not bus.isdecimal() or not address.isdecimal():
            continue
        found.append(_row(path.name, int(bus), int(address),
                          _field(path, "product"), _field(path, "serial")))
    return found


def _from_libusb():
    try:
        devices = [item for item in _usb_devices()
                   if item.bus is not None and item.address is not None]
    except RadioOpenError:
        return []
    named = _windows_names() if devices else []
    listed = Counter(item.port_numbers for item in devices)
    described = Counter(item["chain"] for item in named)
    found = []
    for item in devices:
        chain = item.port_numbers
        name = {"product": "", "serial": ""}
        # Two controllers can hold the same chain. A wrong name sets a wrong pin and power limit.
        if chain and listed[chain] == described[chain] == 1:
            name = next(entry for entry in named if entry["chain"] == chain)
        # No real port is 0, so an address cannot pass for one.
        port = ".".join(map(str, chain or (0, item.address)))
        found.append(_row(f"{item.bus}-{port}", item.bus, item.address,
                          name["product"], name["serial"]))
    return sorted(found, key=lambda row: (row["bus"], row["port"]))


def _windows_names():
    global _names_failed
    from . import windows_usb

    try:
        return windows_usb.described(_VENDOR, _PRODUCT)
    except OSError as exc:
        # The peers view lists once a second.
        if not _names_failed:
            _names_failed = True
            logger.warning("USB radio names could not be read: %s", exc, exc_info=True)
        return []


def _load_pyusb():
    global _library_fault
    try:
        import usb.core
        import usb.util
    except ImportError as exc:
        # An installed package that does not load must not pass for one that is not there.
        _library_fault = "" if exc.name == "usb" else "broken"
        raise RadioOpenError("missing") from exc
    if _library_fault == "broken":
        _library_fault = ""
    return usb


def _usb_devices() -> list:
    """Every CH341 that PyUSB sees."""
    global _library_fault
    # PyUSB searches the path and logs an error on each miss.
    if _library_fault == "backend":
        raise RadioOpenError("backend")
    usb = _load_pyusb()
    try:
        return list(usb.core.find(find_all=True, idVendor=_VENDOR, idProduct=_PRODUCT))
    except usb.core.NoBackendError as exc:
        _library_fault = "backend"
        raise RadioOpenError("backend") from exc


def library_fault() -> str:
    """What the last listing or open found wrong with an installed PyUSB: "broken" when it did
    not load, "backend" when it has no libusb."""
    return _library_fault


def _handle_name(device):
    """The product an open device gives, for a radio the system could not name."""
    import usb.util

    try:
        return usb.util.get_string(device, device.iProduct) or ""
    except (OSError, ValueError, NotImplementedError) as exc:
        logger.info("The USB radio gave no product name: %s", exc)
        return ""


def _reason(exc):
    errno = getattr(exc, "errno", None)
    if errno in (-3, 13):
        return "denied"
    if errno in (-6, 16):
        return "busy"
    return "absent"


def open_radio(info, owner):
    matching = next((item for item in list_radios()
                     if item["port"] == info.get("port")
                     and item["bus"] == info.get("bus")
                     and item["address"] == info.get("address")), None)
    if matching is None:
        raise RadioOpenError("absent")
    usb = _load_pyusb()

    receiver_id = "lora-usb:" + matching["port"]
    try:
        claim = owner.claim(receiver_id, "lora-listener")
    except Exception as exc:
        raise RadioOpenError("busy") from exc
    device = None
    claimed = False
    detached = False
    released = False

    def release():
        nonlocal released
        if released:
            return
        released = True
        try:
            if device is not None:
                try:
                    if claimed:
                        usb.util.release_interface(device, 0)
                finally:
                    if detached:
                        try:
                            device.attach_kernel_driver(0)
                        except (usb.core.USBError, NotImplementedError):
                            pass
                    usb.util.dispose_resources(device)
        finally:
            owner.release(claim)

    try:
        device = next((item for item in _usb_devices()
                       if item.bus == matching["bus"] and item.address == matching["address"]), None)
        if device is None:
            raise RadioOpenError("absent")
        try:
            driven = device.is_kernel_driver_active(0)
        except NotImplementedError:
            # Windows has no kernel driver to detach.
            driven = False
        if driven:
            device.detach_kernel_driver(0)
            detached = True
        try:
            device.set_configuration()
            usb.util.claim_interface(device, 0)
        except NotImplementedError as exc:
            raise RadioOpenError("driver") from exc
        claimed = True

        kind = matching["kind"]
        if not matching["product"]:
            kind = _kind(_handle_name(device).strip().upper())
        bridge = Ch341Bridge(device, rx_enable=kind != "meshstick_v1", release=release)
        if kind == "generic":
            if not bridge.probe():
                bridge.close()
                raise RadioOpenError("unsupported")
        radio = Sx1262(bridge, max_dbm=22 if kind.startswith("meshstick") else 10)
        return radio
    except RadioOpenError:
        release()
        raise
    except (usb.core.USBError, OSError) as exc:
        release()
        raise RadioOpenError(_reason(exc)) from exc
    except BaseException:
        release()
        raise
