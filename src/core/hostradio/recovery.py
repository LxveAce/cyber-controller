"""Read back a borrowed Wi-Fi adapter before returning it to normal use."""

import ctypes as ct
import re
from dataclasses import dataclass
from uuid import UUID

from ..field.codec import mac
from . import wifi_inventory

MAX_ATTEMPTS = 2


class Unavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class Mode:
    name: str
    channel: int | None = None
    operation: int | None = None
    ifindex: int | None = None

    def matches(self, original: "Mode") -> bool:
        return (self.name == original.name and self.operation == original.operation
                and self.ifindex == original.ifindex
                and (original.channel is None or original.channel == self.channel))


def linux_link(name: str) -> dict:
    link = wifi_inventory._NET / name
    device = (link / "device").resolve(strict=True)
    usb = next((p for p in (device, *device.parents) if (p / "idVendor").is_file()), None)
    kind = wifi_inventory._read(link / "type")
    state = wifi_inventory._read(link / "operstate")
    return {
        "phy": (link / "phy80211").resolve(strict=True).name,
        "mac": wifi_inventory._read(link / "address").upper(),
        "usb_id": wifi_inventory._usb_id(usb) if usb else "",
        "driver": (device / "driver").resolve(strict=True).name,
        "busy": kind not in {"801", "802", "803"} and state != "down",
    }


def check_link(adapter: dict, routes: set[str]) -> None:
    name = adapter["interface"]
    if name in routes or adapter.get("busy") or adapter.get("connected"):
        raise Unavailable("Wi-Fi adapter is busy.")
    keys = ("phy", "mac", "usb_id", "driver")
    if not adapter.get("external") or not all(adapter.get(k) for k in keys):
        raise Unavailable("USB adapter identity is incomplete.")
    current = linux_link(name)
    if current.get("busy") or current.get("connected"):
        raise Unavailable("Wi-Fi adapter is busy.")
    if any(current.get(k) != adapter[k] for k in keys):
        raise Unavailable("Adapter identity changed or could not be verified.")


def _windows_mode(guid: str) -> Mode:
    # Inventory calls every Windows interface managed, even during a capture.
    interface = (ct.c_ubyte * 16).from_buffer_copy(UUID(guid).bytes_le)
    api = ct.WinDLL("wlanapi.dll", winmode=0x800)
    handle = ct.c_void_p()
    version = ct.c_uint32()
    if api.WlanOpenHandle(2, None, ct.byref(version), ct.byref(handle)):
        raise Unavailable("Windows Wi-Fi service unavailable.")

    def query(opcode):
        size = ct.c_uint32()
        value = ct.c_void_p()
        if api.WlanQueryInterface(handle, interface, opcode, None, ct.byref(size),
                                  ct.byref(value), None):
            raise Unavailable("Windows could not verify the adapter mode.")
        try:
            if size.value != 4 or not value.value:
                raise Unavailable("Windows returned an unknown adapter mode.")
            return ct.c_uint32.from_address(value.value).value
        finally:
            api.WlanFreeMemory(value)

    try:
        if query(6) != 4:  # wlan_intf_opcode_interface_state, disconnected
            raise Unavailable("Wi-Fi adapter is busy.")
        operation = query(12)  # wlan_intf_opcode_current_operation_mode
        if operation not in (1, 4):  # DOT11 station or extensible station
            raise Unavailable("Windows has not confirmed managed mode.")
        return Mode("managed", operation=operation)
    finally:
        api.WlanCloseHandle(handle, None)


def windows_mode(adapter: dict) -> Mode:
    if adapter.get("busy") or adapter.get("connected"):
        raise Unavailable("Wi-Fi adapter is busy.")
    current = next((a for a in wifi_inventory.wifi_adapters()
                    if a["interface"] == adapter["interface"]), None)
    if current is None:
        raise FileNotFoundError("USB adapter missing.")
    if not current.get("external") or current.get("reason"):
        raise Unavailable("USB adapter unavailable.")
    if (not adapter.get("guid") or current.get("guid") != adapter["guid"]
            or mac(current.get("mac")) != mac(adapter.get("mac"))):
        raise Unavailable("Adapter identity changed or could not be verified.")
    if current.get("busy") or current.get("connected"):
        raise Unavailable("Wi-Fi adapter is busy.")
    return _windows_mode(adapter["guid"])


def linux_mode(adapter: dict, info, routes: set[str], original: Mode | None) -> Mode:
    check_link(adapter, routes)
    result = info()
    if result.code or not result.seen_gone:
        raise Unavailable("Could not read the adapter mode.")
    fields = dict(re.findall(r"(?m)^[ \t]*(wiphy|ifindex|addr|type|channel)[ \t]+(\S+)",
                             result.stdout))
    index = fields.get("ifindex", "")
    if (not index.isdecimal() or int(index) < 1
            or original is not None and int(index) != original.ifindex
            or not fields.get("wiphy", "").isdecimal() or "phy" + fields["wiphy"] != adapter["phy"]
            or not fields.get("addr") or mac(fields["addr"]) != adapter["mac"]):
        raise Unavailable("Adapter identity changed or could not be verified.")
    if fields.get("type") not in ("managed", "monitor"):
        raise Unavailable("Adapter is in use or its mode is unknown.")
    channel = fields.get("channel")
    if channel is not None and not channel.isdecimal():
        raise Unavailable("Could not read the adapter channel.")
    check_link(adapter, routes)
    return Mode(fields["type"], int(channel) if channel else None, ifindex=int(index))
