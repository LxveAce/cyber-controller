"""Managed host Wi-Fi scans, normalized to field observations."""

import ctypes as ct
import re
import shutil
import struct
import sys
import threading
import time
import uuid

from .. import tool_process
from ..field import radio_units
from ..field.codec import mac
from ..field.observation import Observation
from ..field.security import SecurityLabel
from ..field.source import SourceRef
from . import wifi_inventory


class ScanError(RuntimeError):
    pass


class _Batch:
    def __init__(self, interface, window, previous):
        self.source = SourceRef("host_wifi", interface, air=True)
        self.now = time.time()
        self.window = window
        self.previous = previous
        self.stamps = {}
        self.stale = 0
        self.timed = 0
        self.rows = []

    def add(self, address, ssid, auth, *, mhz=None, channel=None, band="",
            rssi=None, quality=None, age=None, stamp=None, flags=None):
        try:
            address = mac(address)
        except ValueError:
            return
        if quality is not None and 0 <= quality <= 100:
            rssi = round(quality / 2 - 100)
        if rssi is None or not -127 <= rssi <= 0:
            return
        if mhz and radio_units.band_of(mhz):
            band = radio_units.band_of(mhz)
            channel = radio_units.mhz_to_channel(mhz)
        elif channel and 1 <= channel <= 233:
            mhz = radio_units.channel_to_mhz(channel, band)
        else:
            return
        raw = ssid[:32] if isinstance(ssid, bytes) else None
        text = raw.decode("utf-8", "replace") if raw is not None else ssid
        name = text.replace("\0", "")[:32]
        key = address, raw if raw is not None else name, mhz
        if stamp is not None:
            self.stamps[key] = stamp
        if ((age is not None and age > self.window)
                or (stamp is not None and self.previous.get(key) == stamp)):
            self.stale += 1
            return
        if age is not None:
            self.timed += 1
        self.rows.append(Observation.wifi(
            address=address, name=name, name_hex=raw.hex() if raw is not None else None,
            security=SecurityLabel.of(auth), channel=channel, frequency_mhz=mhz, band=band,
            rssi=rssi, rssi_estimated=quality is not None, flags=flags,
            heard_at=self.now - max(0, age or 0), received_at=self.now, source=self.source,
        ))


def _cipher(text):
    if "CCMP" in text and "TKIP" in text:
        return "CCMP+TKIP"
    return next((name for name in ("GCMP-256", "CCMP-256", "GCMP", "CCMP", "TKIP")
                 if name in text), "CCMP")


def _security(suites, privacy=False, wps=False, ibss=False):
    return SecurityLabel.from_suites(
        suites, privacy=bool(privacy), wps=bool(wps), ibss=bool(ibss)
    ).text


def _summary_auth(value):
    text = value.strip().upper()
    # netsh gives us the whole header. Encryption: None alone says nothing about access.
    auth = re.search(r"(?m)^[ \t]*AUTHENTICATION[ \t]*:[ \t]*(.*)$", text)
    mode = auth[1].strip() if auth else text
    label = SecurityLabel.of(mode)
    if not label.known:
        return ""
    if label.is_open:
        # Open System authentication can still use WEP for encryption.
        if not auth:
            return _security([])
        encryption = re.search(r"(?m)^[ \t]*ENCRYPTION[ \t]*:[ \t]*(.*)$", text)
        cipher = encryption[1].strip() if encryption else ""
        if cipher.startswith("WEP"):
            return _security([], privacy=True)
        return _security([]) if cipher == "NONE" else ""
    methods = []
    if "OWE" in text:
        methods.append("OWE")
    enterprise = any(tag in text for tag in ("802.1X", "EAP", "ENTERPRISE", "WPA3-ENT"))
    if "WPA2" in text or "RSN" in text or (enterprise and "WPA3" in text):
        methods.append("EAP" if enterprise else "PSK")
    if not enterprise and ("WPA3" in text or "SAE" in text):
        methods.append("SAE")
    suites = []
    if re.search(r"\bWPA1?\b", text):
        suites.append(("WPA", ["EAP" if enterprise else "PSK"], _cipher(text)))
    if methods:
        suites.append(("RSN", methods, _cipher(text)))
    if not suites and "WEP" not in text:
        return ""
    return _security(suites, "WEP" in text, "WPS" in text, "IBSS" in text)


def _number(text):
    match = re.match(r"(\d{1,5})(?:\s|%|$)", text)
    return int(match[1]) if match else None


def _nmcli(batch, text):
    for line in text.splitlines():
        fields = re.findall(r"((?:\\.|[^:\\])*):", line + ":")
        if len(fields) != 6:
            continue
        address, name, channel, freq, signal, security = (
            re.sub(r"\\([:\\])", r"\1", field) for field in fields
        )
        batch.add(address, name, _summary_auth(security), channel=_number(channel),
                  mhz=_number(freq), quality=_number(signal))


def _netsh(batch, text):
    for network in re.split(r"(?m)^[ \t]*SSID \d+[ \t]*:[ \t]?", text)[1:]:
        header, *stations = re.split(r"(?m)^\s*BSSID \d+\s*:\s*", network)
        name = header.partition("\n")[0].rstrip("\r")
        auth = _summary_auth(header.partition("\n")[2])
        for station in stations:
            address, _, props = station.partition("\n")
            fields = {k.strip().lower(): v.strip() for k, _, v in
                      (line.partition(":") for line in props.splitlines())}
            band = re.match(r"(2\.4|5|6)\s*GHz", fields.get("band", ""), re.I)
            batch.add(address.strip(), name, auth, quality=_number(fields.get("signal", "")),
                      channel=_number(fields.get("channel", "")), band=band[1] if band else "")


def _ssid(text):
    def unescape(match):
        return bytes.fromhex(match[1].decode()) if match[1] else b"\\"

    return re.sub(rb"\\(?:x([0-9a-fA-F]{2})|\\)", unescape, text.encode())


_AKM = {1: "EAP", 2: "PSK", 3: "EAP", 4: "PSK", 5: "EAP", 6: "PSK",
        8: "SAE", 9: "SAE", 11: "EAP", 12: "EAP", 13: "EAP", 18: "OWE",
        19: "PSK", 20: "PSK", 24: "SAE", 25: "SAE"}


def _methods(text):
    methods = []
    for word in text.upper().split():
        numeric = re.fullmatch(r"(?:00-0F-AC:)?(\d{1,3})", word)
        if numeric:
            methods.append(_AKM.get(int(numeric[1]), numeric[1]))
        elif "802.1X" in word or "EAP" in word:
            methods.append("EAP")
        elif word not in ("IEEE", "SUITE", "B"):
            methods.append(next((tag for tag in ("PSK", "SAE", "OWE") if tag in word),
                                re.sub("[^A-Z0-9-]", "", word)[:16]))
    return methods[:4]


def _iw(batch, text):
    for block in re.split(r"(?m)^BSS\s+", text)[1:]:
        address = block.split("(", 1)[0].split("\n", 1)[0].strip()
        fields = {}
        suites = []
        stamp = None
        age = None
        for line in block.splitlines():
            key, _, value = line.lstrip().removeprefix("* ").partition(":")
            value = value.removeprefix(" ")
            if key in ("WPA", "RSN"):
                suites.append([key, [], "CCMP"])
            elif key == "Authentication suites" and suites:
                suites[-1][1] = _methods(value)
            elif key == "Pairwise ciphers" and suites:
                suites[-1][2] = _cipher(value)
            elif key == "last seen":
                if "boot" in value:
                    stamp = value.split()[0]
                elif match := re.match(r"(\d{1,16}) ms", value):
                    age = int(match[1]) / 1000
            else:
                fields[key] = value
        signal = re.match(r"(-?\d{1,3}(?:\.\d+)?) dBm", fields.get("signal", ""))
        if not signal:
            continue
        cap = fields.get("capability", "")
        channel = fields.get("DS Parameter set", "").removeprefix("channel ")
        auth = ""
        if suites or cap.strip():
            auth = _security(suites, "Privacy" in cap, "WPS" in fields, "IBSS" in cap)
        batch.add(address, _ssid(fields.get("SSID", "")), auth,
                  mhz=_number(fields.get("freq", "")), rssi=round(float(signal[1])),
                  channel=_number(channel) or _number(fields.get("primary channel", "")),
                  age=age, stamp=stamp)


def security_from_elements(data, flags):
    """The WiGLE label from a beacon's information elements and its capability field."""
    suites = []
    wps = False
    pos = 0
    while pos + 2 <= len(data):
        tag, size = data[pos:pos + 2]
        end = pos + 2 + size
        body = data[pos + 2:end]
        pos = end
        if len(body) != size:
            break
        if tag == 221 and body.startswith(b"\x00\x50\xf2\x04"):
            wps = True
            continue
        if tag == 221 and body.startswith(b"\x00\x50\xf2\x01"):
            protocol, body = "WPA", body[4:]
        elif tag == 48:
            protocol = "RSN"
        else:
            continue
        # Version and group cipher precede two counted lists of four-byte selectors.
        pair_end = 8 + 4 * int.from_bytes(body[6:8], "little")
        auth_end = pair_end + 2 + 4 * int.from_bytes(body[pair_end:pair_end + 2], "little")
        if auth_end > len(body):
            continue
        ciphers = ["CCMP-256" if n == 10 else radio_units.CIPHER_NAMES.get(n, "")
                   for n in body[11:pair_end:4]]
        methods = [_AKM.get(n, str(n)) for n in body[pair_end + 5:auth_end:4]]
        suites.append((protocol, methods, _cipher(" ".join(ciphers))))
    return _security(suites, flags & 0x10, wps, flags & 2)


# WLAN_BSS_ENTRY has natural Windows alignment and a fixed WLAN_RATE_SET.
_BSS = struct.Struct("<I32s4x6s2x8xi12xQQH2xI256xII")


def _wlan(batch, data):
    if len(data) < 8:
        raise ScanError("Incomplete Windows Wi-Fi list")
    size, count = struct.unpack_from("<II", data)
    if size > len(data) or 8 + count * _BSS.size > size:
        raise ScanError("Invalid Windows Wi-Fi list")
    for i in range(count):
        start = 8 + i * _BSS.size
        length, name, address, rssi, _, host, flags, khz, offset, length_ie = (
            _BSS.unpack_from(data, start)
        )
        if length > 32 or (length_ie and offset < _BSS.size) or start + offset + length_ie > size:
            continue
        ies = data[start + offset:start + offset + length_ie]
        # ullHostTimestamp is a Windows FILETIME, unlike the AP's own timestamp.
        age = batch.now - (host / 10_000_000 - 11644473600) if host else None
        batch.add(address.hex(":"), name[:length], security_from_elements(ies, flags),
                  mhz=khz // 1000, rssi=rssi, age=age, stamp=host or None, flags=flags)


def _windows_scan(guid, stop):
    try:
        interface = (ct.c_ubyte * 16).from_buffer_copy(uuid.UUID(guid).bytes_le)
        api = ct.WinDLL("wlanapi.dll", winmode=0x800)
    except (ValueError, OSError, AttributeError) as exc:
        raise ScanError("Windows Wi-Fi API or interface GUID unavailable") from exc
    handle = ct.c_void_p()
    version = ct.c_uint32()
    if api.WlanOpenHandle(2, None, ct.byref(version), ct.byref(handle)):
        raise ScanError("Windows Wi-Fi service unavailable")
    try:
        code = api.WlanScan(handle, interface, None, None, None)
        if code:
            raise ScanError("Windows Wi-Fi scan denied" if code == 5 else "Windows Wi-Fi scan failed")
        # WlanScan queues an asynchronous scan. Allow the driver its four-second window.
        if stop.wait(4):
            raise ScanError("Scan cancelled")
        result = ct.c_void_p()
        if api.WlanGetNetworkBssList(handle, interface, None, 3, False, None, ct.byref(result)):
            raise ScanError("Windows Wi-Fi results unavailable")
        if not result:
            raise ScanError("Missing Windows Wi-Fi list")
        try:
            size = ct.c_uint32.from_address(result.value).value
            if not 8 <= size <= 16 * 1024 * 1024:
                raise ScanError("Invalid Windows Wi-Fi list size")
            return ct.string_at(result, size)
        finally:
            api.WlanFreeMemory(result)
    finally:
        api.WlanCloseHandle(handle, None)


def _capture(program, args, timeout):
    if not program:
        raise ScanError("Program unavailable")
    result = tool_process.capture(
        tool_process.Command([program, *args], tool_process.Touch.COMPUTER), whole=timeout)
    if result.code is tool_process.CANCELLED:
        raise ScanError("Scan cancelled")
    if result.code is tool_process.TIMED_OUT or result.code is tool_process.SILENT:
        raise ScanError("Scan timed out")
    if result.code:
        error = result.stderr.lower()
        if "busy" in error:
            raise ScanError("Adapter busy")
        if any(word in error for word in ("permitted", "permission", "denied", "authorized")):
            raise ScanError("Scan permission denied")
        raise ScanError("Scan failed")
    return result.stdout


class Scanner:
    """One adapter's scan method and freshness history."""

    def __init__(self, adapter, stop, direct=False):
        self.interface = adapter["interface"]
        self.guid = adapter.get("guid", "")
        self.stop = stop
        self.direct = direct
        self.method = self.fallback = self.freshness = ""
        self.stale = 0
        self._previous = {}
        self._last_read = None

    def _read(self, method):
        if method == "wlanapi":
            return _windows_scan(self.guid, self.stop)
        if method == "netsh":
            return _capture(shutil.which("netsh"), [
                "wlan", "show", "networks", "mode=bssid", "interface=" + self.interface,
            ], 10)
        if method == "nmcli":
            return _capture(shutil.which("nmcli"), [
                "-t", "-e", "yes", "-f", "BSSID,SSID,CHAN,FREQ,SIGNAL,SECURITY",
                "device", "wifi", "list", "ifname", self.interface, "--rescan", "yes",
            ], 10)
        return _capture(shutil.which("iw"), ["dev", self.interface, "scan"], 12)

    def sweep(self) -> list[Observation]:
        if sys.platform == "win32":
            methods = (("wlanapi", _wlan), ("netsh", _netsh))
        elif sys.platform.startswith("linux"):
            methods = (("nmcli", _nmcli), ("iw", _iw))
            if self.direct:
                methods = tuple(reversed(methods))
        else:
            raise ScanError("Wi-Fi surveys require Windows or Linux")
        started = time.monotonic()
        self.stale = 0
        self.fallback = self.freshness = ""
        with tool_process.for_work(self.stop):
            for method, parse in methods:
                self.method = method
                if self.stop.is_set():
                    raise ScanError("Scan cancelled")
                try:
                    data = self._read(method)
                    now = time.monotonic()
                    window = now - started
                    if self._last_read is not None:
                        window = max(window, min(25, now - self._last_read))
                    batch = _Batch(self.interface, window + 1.5, self._previous)
                    parse(batch, data)
                except (ScanError, OSError) as exc:
                    if self.stop.is_set():
                        raise ScanError("Scan cancelled") from exc
                    reason = str(exc) if isinstance(exc, ScanError) else "System error"
                    if self.fallback:
                        raise ScanError(f"{self.fallback}. {method}: {reason}") from exc
                    self.fallback = f"{method}: {reason}"
                    if method == "iw" and reason != "Adapter busy":
                        self.direct = False
                    continue
                if self.stop.is_set():
                    raise ScanError("Scan cancelled")
                self._previous = batch.stamps
                self._last_read = now
                self.stale = batch.stale
                if batch.rows:
                    self.freshness = "reported" if batch.timed == len(batch.rows) else "unknown"
                return batch.rows


def sweep_once(adapter) -> list[Observation]:
    interface = adapter.get("interface") if isinstance(adapter, dict) else adapter
    for item in wifi_inventory.wifi_adapters():
        if item["interface"] == interface:
            if item.get("reason"):
                raise ScanError(item["reason"])
            return Scanner(item, threading.Event()).sweep()
    raise ScanError("Wi-Fi adapter not found")
