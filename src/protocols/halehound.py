"""HaleHound protocol — serial parser for HaleHound multi-protocol firmware.

HaleHound is a multi-protocol offensive security firmware supporting WiFi,
BLE, SubGHz (CC1101), NFC (PN532), NRF24, and MouseJack modules, plus a
Guardian rogue-AP detector. It is the broadest of the recovered parsers.

This parser is ported from the universal-flasher-ui DeviceProtocol port, but
adapted to cyber-controller's BaseProtocol contract: it returns the records of
events.py, and three of its own, instead of Target objects.

Reconstructed event-line formats — SPECULATIVE / UNVERIFIED (source-grounded vs
Wontfallo/CYD-ESP32, the readable mirror of the binary-only JesseCHale/HaleHound-CYD): HaleHound is
touchscreen-only and does NOT emit these bracketed lines over USB serial (its serial port is
debug-output + a target-UART passthrough, not a recon stream). These formats are ported from the
ESP32-DIV lineage; the parser below is best-effort/read-only and never fabricates a target — an
unrecognized line falls through to a generic `info` event. Do not treat these as confirmed device output.
    [WIFI] SSID: NetworkName | BSSID: AA:BB:CC:DD:EE:FF | CH: 6 | RSSI: -42 | ENC: WPA2
    [WIFI_STA] MAC: AA:BB:CC:DD:EE:FF | RSSI: -55 | AP_BSSID: 11:22:33:44:55:66
    [BLE] Name: Device | ADDR: AA:BB:CC:DD:EE:FF | RSSI: -60 | Type: Random
    [SUBGHZ] Freq: 315.00MHz | Mod: ASK | Data: AA BB CC DD | RSSI: -30
    [NFC] UID: 04:AB:CD:EF:12:34:56 | ATQA: 0044 | SAK: 00 | Type: NTAG215
    [NRF24] Channel: 76 | Addr: AA:BB:CC:DD:EE | Payload: 48656C6C6F
    [MOUSEJACK] Device: Logitech | Addr: AA:BB:CC:DD:EE | Type: Mouse
    [IOT] IP: 192.168.1.50 | MAC: AA:BB:CC:DD:EE:FF | Service: HTTP | Port: 80
    [GUARDIAN] ROGUE AP: EvilTwin | BSSID: AA:BB:CC:DD:EE:FF | CH: 6 | RSSI: -30
"""

from __future__ import annotations

import re
from typing import Annotated

from src.core.serial_handler import _CappedLine
from src.models.action import TargetAction
from src.models.target import TargetType
from src.protocols.base import BaseProtocol, CommandInfo
from src.protocols.events import (
    _LINE,
    ApSeen,
    BleSeen,
    ClientSeen,
    Event,
    Length,
    LineKind,
    Mac,
    NfcSeen,
    Range,
    SubGhzSeen,
    TextLine,
    channel_of,
    number_of,
    record,
    rssi_of,
)

# Only a marker at the start of a line identifies a record. A network name can contain a second
# marker and turn a rogue AP alert into an ordinary sighting if matched anywhere else. Exclude
# the pipe delimiter from fields to avoid excessive backtracking on missing delimiters. Callers
# trim whitespace.

# WiFi AP
_RE_WIFI_AP = re.compile(
    r"^\[WIFI\]\s*SSID:([^|]+?)\|\s*BSSID:\s*([0-9A-Fa-f:]{17})"
    r"\s*\|\s*CH:\s*(\d+)\s*\|\s*RSSI:\s*(-?\d+)"
)

# WiFi Station
_RE_WIFI_STA = re.compile(
    r"^\[WIFI_STA\]\s*MAC:\s*([0-9A-Fa-f:]{17})\s*\|\s*RSSI:\s*(-?\d+)"
)

# BLE device
_RE_BLE = re.compile(
    r"^\[BLE\]\s*Name:([^|]+?)\|\s*ADDR:\s*([0-9A-Fa-f:]{17})\s*\|\s*RSSI:\s*(-?\d+)"
)

# SubGHz signal (with RSSI)
_RE_SUBGHZ = re.compile(
    r"^\[SUBGHZ\]\s*Freq:\s*([\d.]+\s*MHz)\s*\|\s*Mod:\s*(\w+)\s*\|\s*Data:([^|]+?)\|\s*RSSI:\s*(-?\d+)"
)

# SubGHz without RSSI
_RE_SUBGHZ_NORSSI = re.compile(
    r"^\[SUBGHZ\]\s*Freq:\s*([\d.]+\s*MHz)\s*\|\s*Mod:\s*(\w+)\s*\|\s*Data:\s*(.+)"
)

# NFC tag
_RE_NFC = re.compile(
    r"^\[NFC\]\s*UID:\s*([0-9A-Fa-f:]+)\s*\|\s*ATQA:\s*(\w+)\s*\|\s*SAK:\s*(\w+)"
)

# NRF24 packet
_RE_NRF24 = re.compile(
    r"^\[NRF24\]\s*Channel:\s*(\d+)\s*\|\s*Addr:\s*([0-9A-Fa-f:]+)\s*\|\s*Payload:\s*(\S+)"
)

# MouseJack device
_RE_MOUSEJACK = re.compile(
    r"^\[MOUSEJACK\]\s*Device:([^|]+?)\|\s*Addr:\s*([0-9A-Fa-f:]+)\s*\|\s*Type:\s*(\w+)"
)

# IoT Recon result
_RE_IOT = re.compile(
    r"^\[IOT\]\s*IP:\s*([\d.]+)\s*\|\s*MAC:\s*([0-9A-Fa-f:]{17})\s*\|\s*Service:\s*(\w+)"
)

# Guardian rogue AP
_RE_GUARDIAN = re.compile(
    r"^\[GUARDIAN\]\s*ROGUE\s*AP:([^|]+?)\|\s*BSSID:\s*([0-9A-Fa-f:]{17})"
    r"\s*\|\s*CH:\s*(\d+)\s*\|\s*RSSI:\s*(-?\d+)"
)

# What a record keeps of a name.
_NAME = 64
# The highest channel number of any Wi-Fi band, in 6 GHz.
_LAST_CHANNEL = 233
_Text = Annotated[str, Length(0, _LINE)]


@record
class NrfHeard(Event):
    """A packet the 2.4 GHz radio read."""

    OLD = "nrf24_found"
    OLD_KEYS = {"channel": "channel", "addr": "addr", "payload": "payload"}
    #: This radio's channels start at 0, where a Wi-Fi channel starts at 1.
    channel: Annotated[int, Range(0, 999_999_999)] | None
    addr: _Text
    payload: _Text


@record
class MouseJackFound(Event):
    """A wireless mouse or keyboard, by its maker and the address of its radio."""

    OLD = "mousejack"
    OLD_KEYS = {"device": "device", "addr": "addr", "device_type": "device_type"}
    device: _Text
    addr: _Text
    device_type: _Text


@record
class IotFound(Event):
    """A service on a host of the network the board joined."""

    OLD = "iot_found"
    OLD_KEYS = {"ip": "ip", "mac": "mac", "service": "service"}
    ip: _Text
    #: As the board printed it. No reader takes it for an identity.
    mac: _Text
    service: _Text


class HaleHoundProtocol(BaseProtocol):
    """Parser and command formatter for HaleHound firmware."""

    @property
    def protocol_name(self) -> str:
        return "halehound"

    capabilities = frozenset({"ble", "nfc", "nrf24", "subghz", "wifi", "gps"})  # GPS via WiGLE

    # The Wontfallo/CYD-ESP32 mirror of JesseCHale/HaleHound-CYD shows touchscreen control only.
    # USB carries debug output and UART passthrough. WiGLE records go to SD. Avoid offering
    # serial controls the firmware would ignore.
    driver_type = "controlmap"

    def parse_line(self, line: str) -> Event | None:
        text = line.strip()
        if not text:
            return None
        if len(line) > _LINE or isinstance(line, _CappedLine):
            # The reader may have cut it, so no part of it is taken for a report. The record
            # refuses one past the bound, and that is logged.
            return TextLine.of("halehound", text=str(line), kind=LineKind.INFO)

        m = _RE_WIFI_AP.search(text)
        if m:
            return self._access_point(m, rogue=False)

        m = _RE_WIFI_STA.search(text)
        if m:
            return ClientSeen.of("halehound", address=Mac.of(m.group(1)), ap=None, channel=None,
                                 rssi=rssi_of(m.group(2)), run=None, number=None)

        m = _RE_BLE.search(text)
        if m:
            name = m.group(1).strip()
            return BleSeen.of("halehound", address=Mac.of(m.group(2)), address_type="",
                              name=name[:_NAME], name_hex=None, name_incomplete=len(name) > _NAME,
                              label="", rssi=rssi_of(m.group(3)), company=None, appearance=None,
                              seen_as="")

        m = _RE_SUBGHZ.search(text)
        if m:
            return self._signal(m, rssi=rssi_of(m.group(4)))

        m = _RE_SUBGHZ_NORSSI.search(text)
        if m:
            return self._signal(m, rssi=None)

        m = _RE_NFC.search(text)
        if m:
            return NfcSeen.of("halehound", uid=m.group(1), tag_type="", atqa=m.group(2),
                              sak=m.group(3))

        m = _RE_NRF24.search(text)
        if m:
            return NrfHeard.of("halehound", channel=number_of(m.group(1)), addr=m.group(2),
                               payload=m.group(3))

        m = _RE_MOUSEJACK.search(text)
        if m:
            return MouseJackFound.of("halehound", device=m.group(1).strip(), addr=m.group(2),
                                     device_type=m.group(3))

        m = _RE_IOT.search(text)
        if m:
            return IotFound.of("halehound", ip=m.group(1), mac=m.group(2), service=m.group(3))

        m = _RE_GUARDIAN.search(text)
        if m:
            return self._access_point(m, rogue=True)

        return TextLine.of("halehound", text=text, kind=LineKind.INFO)

    @staticmethod
    def _access_point(m: re.Match[str], *, rogue: bool) -> ApSeen | None:
        name = m.group(1).strip()
        channel = channel_of(m.group(3))
        if channel is not None and channel > _LAST_CHANNEL:
            channel = None
        return ApSeen.of("halehound", address=Mac.of(m.group(2)), name=name[:_NAME],
                         name_incomplete=len(name) > _NAME, channel=channel,
                         rssi=rssi_of(m.group(4)), auth="", band="", rogue=rogue, run=None,
                         number=None)

    @staticmethod
    def _signal(m: re.Match[str], *, rssi: int | None) -> SubGhzSeen | None:
        return SubGhzSeen.of("halehound", frequency=m.group(1).strip(), protocol=m.group(2),
                             code=m.group(3).strip(), rssi=rssi)

    def get_commands(self) -> list[CommandInfo]:
        """Keep the catalog empty unless a serial CLI is confirmed on hardware.
        HaleHound uses a touchscreen. The board ignores menu names on serial, which
        could make the app report an offensive transmission as sent when nothing left
        the host. The app handles flashing and serial monitoring only.
        """
        return []

    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        """Return "" for this controlmap device. It has no serial command channel.
        Formatting a command could falsely report a transmission.
        """
        return ""

    def identify(self, line: str) -> bool:
        markers = (
            "[GUARDIAN]",
            "[MOUSEJACK]",
            "[NRF24]",
            "[IOT]",
            "[WIFI_STA]",
            "HaleHound",
        )
        return any(m in line for m in markers)


TARGET_ACTIONS: dict[TargetType, list[TargetAction]] = {
}


# An empty map keeps Broadcast from reporting a send to a device that ignores serial commands.
BROADCAST_CAPABILITIES: dict = {}
