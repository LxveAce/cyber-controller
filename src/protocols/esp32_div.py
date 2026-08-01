"""ESP32-DIV protocol — serial parser for cifertech/ESP32-DIV firmware.

WARNING: ESP32-DIV is a penetration testing tool. Use ONLY in authorized
environments with explicit written permission. Unauthorized use of WiFi
deauthentication, packet capture, or wireless attacks is illegal under
the Computer Fraud and Abuse Act (18 U.S.C. § 1030) and equivalent laws
worldwide. This protocol parser enables lawful security research, CTF
competition, and authorized red-team engagements only.
"""

from __future__ import annotations

import re

from src.protocols.base import BaseProtocol, CommandInfo, ParsedEvent

_RE_AP = re.compile(
    r"(?:\[WiFi\]\s*)?AP:\s*SSID=(.+?)\s+BSSID=([\da-fA-F:]{17})\s+"
    r"CH=(\d+)\s+RSSI=(-?\d+)(?:\s+ENC=(\S+))?",
)

_RE_AP_ALT = re.compile(
    r"SSID:\s*(.+?)\s*\|\s*BSSID:\s*([\da-fA-F:]{17})\s*\|\s*"
    r"CH:\s*(\d+)\s*\|\s*RSSI:\s*(-?\d+)(?:\s*\|\s*ENC:\s*(\S+))?",
)

_RE_STA = re.compile(
    r"(?:\[WiFi\]\s*)?STA:\s*MAC=([\da-fA-F:]{17})\s+"
    r"BSSID=([\da-fA-F:]{17})\s+RSSI=(-?\d+)",
)

_RE_STA_ALT = re.compile(
    r"Client:\s*([\da-fA-F:]{17})\s+AP:\s*([\da-fA-F:]{17})\s+RSSI:\s*(-?\d+)",
    re.IGNORECASE,
)

_RE_BLE = re.compile(
    r"(?:\[BLE\]\s*)?(?:DEV|Device):\s*(?:MAC=)?([\da-fA-F:]{17})\s+"
    r"(?:Name=)?(.+?)\s+RSSI=(-?\d+)",
)

_RE_PMKID = re.compile(
    r"\[PMKID\]\s*([\da-fA-F:]{17})\s+(.+)",
    re.IGNORECASE,
)

_RE_HANDSHAKE = re.compile(
    r"(?:Handshake|EAPOL)\s+(?:captured|found).*?([\da-fA-F:]{17})",
    re.IGNORECASE,
)

# Make the entire tail optional. An optional MAC inside the tail would let the lazy match stop
# before the address.
_RE_DEAUTH = re.compile(
    r"(?:Deauth|DEAUTH)\s+(?:sent|frame|attack)\b(?:.*?([\da-fA-F:]{17}))?",
    re.IGNORECASE,
)

_RE_BEACON = re.compile(r"Beacon\s+(?:spam|flood|sent)", re.IGNORECASE)

_RE_PACKET = re.compile(
    r"\[PKT\]\s*(.*)",
)

_RE_SPECTRUM = re.compile(
    r"\[2\.4G\]\s*CH=(\d+)\s+RSSI=(-?\d+)",
)

_RE_NRF = re.compile(
    r"\[NRF\]\s*(.*)",
    re.IGNORECASE,
)

_RE_STATUS = re.compile(r"\[DIV\]\s*(.*)")
_RE_WIFI_STATUS = re.compile(r"\[WiFi\]\s*(.*)")
_RE_BLE_STATUS = re.compile(r"\[BLE\]\s*(.*)")
_RE_ERROR = re.compile(r"(?:\[ERR\]|Error:)\s*(.*)", re.IGNORECASE)
_RE_VERSION = re.compile(r"(?:ESP32-DIV|DIV)\s+v?([\d.]+)", re.IGNORECASE)
_RE_SAVE = re.compile(r"(?:Saved|SD:)\s*(.*)", re.IGNORECASE)


class Esp32DivProtocol(BaseProtocol):
    """Parser and command formatter for ESP32-DIV firmware."""

    def __init__(self) -> None:
        super().__init__()
        # The stream omits row numbers. Keep the first position for each MAC so repeat sightings
        # cannot shift later rows.
        self._ap_index = 0
        self._ap_indices: dict[str, int] = {}
        self._sta_index = 0
        self._sta_indices: dict[str, int] = {}

    def reset_scan_index(self) -> None:
        """Reset the AP scan ordinals — call when the device's AP list is cleared
        (`clearlist -a`/reboot) so `select ap {index}` restarts at 0. Wired from the command sink;
        a UI-only Clear that never reaches the device must NOT call this."""
        self._ap_index = 0
        self._ap_indices.clear()

    def reset_station_index(self) -> None:
        """Reset the station scan ordinals — call on `clearlist -s`/reboot. DIV keeps a separate
        station list, so `select sta {index}` restarts at 0 when the STATION list is cleared."""
        self._sta_index = 0
        self._sta_indices.clear()

    def _assign_ap_index(self, bssid: str) -> int:
        existing = self._ap_indices.get(bssid)
        if existing is not None:
            return existing
        idx = self._ap_index
        self._ap_indices[bssid] = idx
        self._ap_index += 1
        return idx

    def _assign_sta_index(self, mac: str) -> int:
        existing = self._sta_indices.get(mac)
        if existing is not None:
            return existing
        idx = self._sta_index
        self._sta_indices[mac] = idx
        self._sta_index += 1
        return idx

    @property
    def protocol_name(self) -> str:
        return "esp32-div"

    capabilities = frozenset({"ble", "nrf24", "wifi", "gps"})  # gps: source-confirmed GPS Wardriver (gps.cpp)

    # Stock cifertech ESP32-DIV is TOUCH/button-operated and speaks nothing STRUCTURED over serial
    # (verified vs the firmware; re-verified 2026-07-30 vs cifertech/ESP32-DIV wifi.cpp — its Serial
    # output is debug/status only, e.g. [PCAP]/[CP]/init-failed, no AP:/STA:/BLE: scan lines). The
    # serial CLI is the separate ESP32-DIV *serial fork*, esp32_div_serial.py. So model stock as a
    # no-CLI "controlmap" node: CC neither probes it nor offers phantom serial buttons. It still
    # parses any lines the board prints (parse_line) and is still identified.
    driver_type = "controlmap"

    def parse_line(self, line: str) -> ParsedEvent | None:
        line = line.strip()
        if not line:
            return None

        # A nearby device can put AP or station text in its BLE name. Parsing that name as a row
        # would shift every later index. Genuine AP and station rows lack the BLE device marker.
        ble = _RE_BLE.search(line)

        m = None if ble else (_RE_AP.search(line) or _RE_AP_ALT.search(line))
        if m:
            bssid = m.group(2)
            return ParsedEvent(
                event_type="ap_found",
                data={
                    "ssid": m.group(1).strip(),
                    "bssid": bssid,
                    "channel": int(m.group(3)),
                    "rssi": int(m.group(4)),
                    "encryption": (m.group(5) or "").strip(),
                    "index": self._assign_ap_index(bssid),
                },
                raw=line,
            )

        m = None if ble else (_RE_STA.search(line) or _RE_STA_ALT.search(line))
        if m:
            mac = m.group(1)
            return ParsedEvent(
                event_type="client_found",
                data={
                    "mac": mac,
                    "bssid": m.group(2),
                    "rssi": int(m.group(3)),
                    "index": self._assign_sta_index(mac),
                },
                raw=line,
            )

        m = ble
        if m:
            return ParsedEvent(
                event_type="ble_found",
                data={
                    "mac": m.group(1),
                    "name": m.group(2).strip(),
                    "rssi": int(m.group(3)),
                },
                raw=line,
            )

        m = _RE_PMKID.search(line)
        if m:
            return ParsedEvent(
                event_type="pmkid_captured",
                data={"bssid": m.group(1), "pmkid": m.group(2).strip()},
                raw=line,
            )

        m = _RE_HANDSHAKE.search(line)
        if m:
            return ParsedEvent(
                event_type="handshake_captured",
                data={"bssid": m.group(1) or ""},
                raw=line,
            )

        m = _RE_DEAUTH.search(line)
        if m:
            return ParsedEvent(
                event_type="deauth_sent",
                data={"target": m.group(1) or ""},
                raw=line,
            )

        if _RE_BEACON.search(line):
            return ParsedEvent(event_type="beacon_flood", raw=line)

        m = _RE_PACKET.search(line)
        if m:
            return ParsedEvent(
                event_type="packet",
                data={"info": m.group(1).strip()},
                raw=line,
            )

        m = _RE_SPECTRUM.search(line)
        if m:
            return ParsedEvent(
                event_type="spectrum",
                data={"channel": int(m.group(1)), "rssi": int(m.group(2))},
                raw=line,
            )

        m = _RE_NRF.search(line)
        if m:
            return ParsedEvent(
                event_type="nrf_data",
                data={"message": m.group(1).strip()},
                raw=line,
            )

        m = _RE_VERSION.search(line)
        if m:
            return ParsedEvent(
                event_type="version",
                data={"version": m.group(1)},
                raw=line,
            )

        m = _RE_SAVE.search(line)
        if m:
            return ParsedEvent(
                event_type="save",
                data={"message": m.group(1).strip()},
                raw=line,
            )

        m = _RE_ERROR.search(line)
        if m:
            return ParsedEvent(
                event_type="error",
                data={"message": m.group(1).strip()},
                raw=line,
            )

        m = _RE_STATUS.search(line)
        if m:
            return ParsedEvent(
                event_type="status",
                data={"message": m.group(1).strip()},
                raw=line,
            )

        m = _RE_WIFI_STATUS.search(line) or _RE_BLE_STATUS.search(line)
        if m:
            return ParsedEvent(
                event_type="status",
                data={"message": m.group(1).strip()},
                raw=line,
            )

        return ParsedEvent(event_type="info", data={"message": line}, raw=line)

    def get_commands(self) -> list[CommandInfo]:
        # The firmware reads filters only while the sniffer screen is open. They are unavailable
        # as general serial commands.
        return []

    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        if args:
            arg_str = " ".join(str(v) for v in args.values())
            return f"{cmd} {arg_str}"
        return cmd

    def identify(self, line: str) -> bool:
        markers = ("[DIV]", "ESP32-DIV", "esp32-div", "CiferTech", "cifertech")
        return any(m in line for m in markers)


AUTH_WARNING = (
    "ESP32-DIV is a penetration testing tool. Use ONLY in authorized "
    "environments with explicit written permission. Unauthorized wireless "
    "attacks are illegal."
)

TARGET_ACTIONS: dict = {}  # stock DIV is touch-only: no serial per-target actions


BROADCAST_CAPABILITIES: dict = {}  # stock DIV is touch-only: no serial broadcast verbs
