"""Discovery and exclusive opening of USB LoRa radios."""

from pathlib import Path

from .ch341 import Ch341Bridge
from .sx1262 import Sx1262


_SYSFS = Path("/sys/bus/usb/devices")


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


def list_radios():
    if not _SYSFS.is_dir():
        return []
    found = []
    for path in sorted(_SYSFS.iterdir(), key=lambda item: item.name):
        if ":" in path.name or _field(path, "idVendor").lower() != "1a86":
            continue
        if _field(path, "idProduct").lower() != "5512":
            continue
        bus, address = _field(path, "busnum"), _field(path, "devnum")
        if not bus.isdecimal() or not address.isdecimal():
            continue
        product = _field(path, "product")[:64].upper()
        found.append({"port": path.name, "bus": int(bus), "address": int(address),
                      "product": product, "serial": _field(path, "serial")[:32],
                      "kind": _kind(product)})
    return found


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
    try:
        import usb.core
        import usb.util
    except ImportError as exc:
        raise RadioOpenError("missing") from exc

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
        device = next((item for item in usb.core.find(find_all=True, idVendor=0x1A86,
                                                       idProduct=0x5512)
                       if item.bus == matching["bus"] and item.address == matching["address"]), None)
        if device is None:
            raise RadioOpenError("absent")
        if device.is_kernel_driver_active(0):
            device.detach_kernel_driver(0)
            detached = True
        device.set_configuration()
        usb.util.claim_interface(device, 0)
        claimed = True

        bridge = Ch341Bridge(device, rx_enable=matching["kind"] != "meshstick_v1",
                             release=release)
        if matching["kind"] == "generic":
            if not bridge.probe():
                bridge.close()
                raise RadioOpenError("unsupported")
        radio = Sx1262(bridge, max_dbm=22 if matching["kind"].startswith("meshstick") else 10)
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
