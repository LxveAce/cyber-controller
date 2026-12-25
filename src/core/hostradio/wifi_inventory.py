"""Local Wi-Fi interfaces and the capabilities their drivers report."""

import platform
import re
import shutil
import sys
import time
from pathlib import Path

from .. import tool_process
from ..field.radio_units import band_of

_NET = Path("/sys/class/net")
_USB = Path("/sys/bus/usb/devices")
_BANDS = ("2.4", "5", "6")
_capabilities = {}
_linux_reason = ""

_USB_CHIPS = {
    "0cf3:7010": ("Atheros AR7010", "ath9k_htc/htc_7010"),
    "0cf3:9271": ("Atheros AR9271", "ath9k_htc/htc_9271"),
    "148f:7601": ("MediaTek MT7601U", "mt7601u"),
    "148f:7610": ("MediaTek MT7610U", "mediatek/mt7610u"),
    "0e8d:7612": ("MediaTek MT7612U", "mediatek/mt7662u"),
    "0e8d:7961": ("MediaTek MT7921AU", "mediatek/WIFI_RAM_CODE_MT7961"),
    "0e8d:7925": ("MediaTek MT7925U", "mediatek/mt7925/WIFI_RAM_CODE_MT7925"),
    "0bda:8812": ("Realtek RTL8812AU", "rtw88/rtw8812a_fw"),
    "0bda:8813": ("Realtek RTL8814AU", "rtw88/rtw8814a_fw"),
    "0bda:b812": ("Realtek RTL8822BU", "rtw88/rtw8822b_fw"),
    "0bda:c812": ("Realtek RTL8822CU", "rtw88/rtw8822c_fw"),
    "0bda:0811": ("Realtek RTL8821AU", "rtw88/rtw8821a_fw"),
}
_DRIVERS = {
    "brcmfmac": "Broadcom", "ath9k_htc": "Atheros AR9271/7010",
    "carl9170": "Atheros AR9170", "rt2800usb": "Ralink RT2800",
    "mt7601u": "MediaTek MT7601U", "mt76x0u": "MediaTek MT7610U",
    "mt76x2u": "MediaTek MT7612U", "mt7921u": "MediaTek MT7921AU",
    "mt7921e": "MediaTek MT7921", "mt7925u": "MediaTek MT7925",
    "mt7925e": "MediaTek MT7925",
}


def _chipset(usb_id, driver):
    if usb_id in _USB_CHIPS:
        return _USB_CHIPS[usb_id][0]
    realtek = re.search(r"(81[789]\d|87[12]\d|88\d\d|89\d\d)[a-z]*$", driver, re.I)
    family = "Realtek RTL" + realtek[0].upper() if realtek else ""
    return _DRIVERS.get(driver, family)


def _band_label(bands):
    return " / ".join(bands) + " GHz" if bands else "Unknown"


def parse_phy(text: str) -> tuple[list[str], bool]:
    enabled = set()
    for line in text.splitlines():
        match = re.search(r"\*\s+(\d{4}) MHz\b", line)
        if match and "disabled" not in line:
            enabled.add(band_of(int(match[1])))
    monitor = bool(re.search(r"(?m)^\s*\*\s+monitor\s*$", text))
    return [band for band in _BANDS if band in enabled], monitor


def _phy_info(phy, driver, usb_id, device):
    key = phy, driver, usb_id, device
    now = time.monotonic()
    until, bands, monitor = _capabilities.get(key, (0, [], False))
    if until <= now:
        iw = shutil.which("iw")
        if iw:
            result = tool_process.capture(
                tool_process.Command([iw, "phy", phy, "info"], tool_process.Touch.COMPUTER),
                whole=5)
            if not result.code and "MHz" in result.stdout:
                bands, monitor = parse_phy(result.stdout)
        _capabilities[key] = now + 60, bands, monitor
    return bands.copy(), monitor


def _read(path):
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def _usb_id(device):
    return (_read(device / "idVendor") + ":" + _read(device / "idProduct")).lower()


def _linux():
    for link in _NET.glob("*"):
        if re.fullmatch(r"qmack\d", link.name):
            continue
        phy = (link / "phy80211").resolve().name if (link / "phy80211").exists() else ""
        if not phy and not (link / "wireless").is_dir():
            continue
        device = (link / "device").resolve()
        driver = (device / "driver").resolve().name if (device / "driver").exists() else ""
        usb = next((p for p in (device, *device.parents) if (p / "idVendor").is_file()), None)
        usb_id = _usb_id(usb) if usb else ""
        product = _read(usb / "product") if usb else ""
        chipset = _chipset(usb_id, driver)
        bands, monitor = _phy_info(phy, driver, usb_id, device) if phy else ([], False)
        kind = "monitor" if _read(link / "type") in {"801", "802", "803"} else "managed"
        reason = ""
        if kind == "monitor":
            reason = "Interface is in monitor mode."
        elif phy and not bands:
            reason = "No enabled bands reported. Check iw, the driver and regulatory settings."
        yield {
            "interface": link.name, "phy": phy, "driver": driver, "external": usb is not None,
            "usb_id": usb_id, "product": product, "chipset": chipset,
            "label": chipset or product or driver or "Wi-Fi adapter",
            "bands": bands, "band_label": _band_label(bands), "monitor": monitor,
            "mac": _read(link / "address").upper(), "type": kind,
            "autosuspend": _read(usb / "power/control") if usb else "", "reason": reason,
        }


def _sections(text, field):
    parts = re.split(rf"(?im)^[ \t]*{field}[ \t]*:[ \t]*([^\r\n]+)", text)
    for index in range(1, len(parts), 2):
        yield parts[index].strip(), parts[index + 1]


def parse_interfaces(text: str, drivers: str = "") -> list[dict]:
    capabilities = dict(_sections(drivers, "Interface name"))
    adapters = []
    for name, block in _sections(text, "Name"):
        fields = {}
        for line in block.splitlines():
            key, _, value = line.partition(":")
            fields[key.strip().lower()] = value.strip()
        details = capabilities.get(name, "")
        supported = set(re.findall(r"\b(2\.4|5|6)\s*GHz\b", details, re.I))
        if re.search(r"802\.11[bg]\b", details):
            supported.add("2.4")
        if re.search(r"802\.11ac?\b", details):
            supported.add("5")
        bands = [band for band in _BANDS if band in supported]
        product = fields.get("description", "")
        driver = next(_sections(details, "Driver"), ("", ""))[0]
        off = re.search(r"(?im)^[ \t]*(?:Radio status\s*:\s*)?(?:Hardware|Software) Off\b", block)
        adapters.append({
            "interface": name, "guid": fields.get("guid", "").strip("{}"),
            "phy": "", "driver": driver, "external": "usb" in product.lower(),
            "usb_id": "", "product": product, "chipset": "", "label": product or driver or name,
            "bands": bands, "band_label": _band_label(bands), "monitor": False,
            "mac": fields.get("physical address", "").upper(), "type": "managed",
            "autosuspend": "", "reason": "Wi-Fi radio is off." if off else "",
        })
    return adapters


def _windows():
    netsh = shutil.which("netsh")
    if not netsh:
        return []
    interfaces = tool_process.capture(
        tool_process.Command([netsh, "wlan", "show", "interfaces"], tool_process.Touch.COMPUTER),
        whole=5)
    if interfaces.code or not interfaces.stdout.strip():
        return []
    drivers = tool_process.capture(
        tool_process.Command([netsh, "wlan", "show", "drivers"], tool_process.Touch.COMPUTER),
        whole=5)
    return parse_interfaces(interfaces.stdout, drivers.stdout if not drivers.code else "")


def wifi_adapters() -> list[dict]:
    global _linux_reason
    if sys.platform == "win32":
        adapters = _windows()
    elif sys.platform.startswith("linux"):
        adapters = list(_linux())
        _linux_reason = "" if adapters else _usb_diagnosis()
    else:
        return []
    return sorted(adapters, key=lambda a: (not a["external"], -len(a["bands"]), a["interface"]))


def missing_reason() -> str:
    if sys.platform == "win32":
        return "No Wi-Fi adapter reported. Check netsh, WLAN AutoConfig and location access."
    if not sys.platform.startswith("linux"):
        return "Host Wi-Fi requires Windows or Linux."
    return _linux_reason or "No Wi-Fi adapter found. Check the driver, firmware and USB power."


def _usb_diagnosis() -> str:
    for usb in _USB.glob("*"):
        usb_id = _usb_id(usb)
        if usb_id == "0bda:1a2b":
            return "USB Wi-Fi adapter appears to be in driver-disc mode."
        if usb_id not in _USB_CHIPS:
            continue
        label, firmware = _USB_CHIPS[usb_id]
        if _read(usb / "power/runtime_status") == "suspended":
            return f"{label} is suspended. Check USB power."
        if not any(Path("/lib/firmware").glob(firmware + "*")):
            return f"{label} has no Wi-Fi interface. Check firmware ({firmware})."
        if not any(p.is_dir() for p in usb.glob("*/driver")):
            return f"{label} has no driver attached. Check support for Linux {platform.release()}."
        return f"{label} has a driver but no interface. Check for USB stalls or low power."
    return ""
