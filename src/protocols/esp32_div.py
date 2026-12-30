"""ESP32-DIV protocol — serial parser for cifertech/ESP32-DIV firmware.

WARNING: ESP32-DIV is a penetration testing tool. Use ONLY in authorized
environments with explicit written permission. Unauthorized use of WiFi
deauthentication, packet capture, or wireless attacks is illegal under
the Computer Fraud and Abuse Act (18 U.S.C. § 1030) and equivalent laws
worldwide. This protocol parser enables lawful security research, CTF
competition, and authorized red-team engagements only.
"""

from __future__ import annotations

import logging
import re
from typing import Annotated

from src.protocols.base import BaseProtocol, CommandInfo, ParsedEvent
from src.protocols.events import (
    _LINE,
    ApListed,
    ApSeen,
    BleSeen,
    ClientSeen,
    Event,
    Length,
    LineKind,
    Mac,
    Range,
    TextLine,
    channel_of,
    number_of,
    record,
    rssi_of,
)

log = logging.getLogger(__name__)

# A name is the only free text in a row and stands before the board's own fields, so a row is
# known by how its line starts and the last fields in it are the board's. One space ends a name:
# a pattern that could give back a run of spaces would hold the reader on a long line.
_RE_AP = re.compile(
    r"(?:\[WiFi\]\s*)?AP:\s*SSID=(.+)\sBSSID=([\da-fA-F:]{17})\s+"
    r"CH=(\d+)\s+RSSI=(-?\d+)(?:\s+ENC=(\S+))?",
)

_RE_AP_ALT = re.compile(
    r"SSID:(.+)\|\s*BSSID:\s*([\da-fA-F:]{17})\s*\|\s*"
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
    r"(?:\[BLE\]\s*)?(?:DEV|Device):\s*(?:MAC=)?([\da-fA-F:]{17})\s"
    r"(?:\s*Name=)?(.+)\sRSSI=(-?\d+)",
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

# What a record keeps of a name, and of a board's word for how a network is secured.
_NAME, _LABEL = 64, 160
_Text = Annotated[str, Length(0, _LINE)]


@record
class DeauthSent(Event):
    """The board said it sent deauthentication frames."""

    OLD = "deauth_sent"
    OLD_KEYS = {"target": "target"}
    #: The address, or the serial form's word for it. Empty when the line gave none.
    target: _Text


@record
class BeaconFlood(Event):
    """The board said it sends made-up beacons."""

    OLD = "beacon_flood"


@record
class Packet(Event):
    """What the board's sniffer said of the frames it read, in its own words."""

    OLD = "packet"
    OLD_KEYS = {"info": "info"}
    info: _Text


@record
class Spectrum(Event):
    """The signal on one channel of the 2.4 GHz radio."""

    OLD = "spectrum"
    OLD_KEYS = {"channel": "channel", "rssi": "rssi"}
    #: This radio's channels start at 0, where a Wi-Fi channel starts at 1.
    channel: Annotated[int, Range(0, 999_999_999)] | None
    rssi: Annotated[int, Range(-128, 127)] | None


@record
class NrfData(Event):
    """What the 2.4 GHz radio read, in the board's own words."""

    OLD = "nrf_data"
    OLD_KEYS = {"message": "message"}
    message: _Text


@record
class Version(Event):
    """The firmware's version, as it prints it."""

    OLD = "version"
    OLD_KEYS = {"version": "version"}
    version: _Text


@record
class Save(Event):
    """What the board said of a file it wrote to its card."""

    OLD = "save"
    OLD_KEYS = {"message": "message"}
    message: _Text


class Rows:
    """Makes the records both forms of this firmware share, for the parser named *source*."""

    def __init__(self, source: str) -> None:
        self._source = source
        self._told: set[str] = set()

    def text(self, kind: LineKind, text: str, line: str) -> TextLine | None:
        # A line past the bound may have been cut by the reader, so no part of it is taken.
        # The record refuses the whole line, and that is logged.
        return TextLine.of(self._source, text=text if len(line) <= _LINE else line, kind=kind)

    def access_point(self, line: str, *, address: Mac | None, name: str, channel: str | None,
                     rssi: str | None, auth: str, run: int | None,
                     number: int | None) -> ApSeen | ApListed | ParsedEvent | None:
        said = dict(name=name[:_NAME], name_incomplete=len(name) > _NAME,
                    channel=channel_of(channel), rssi=rssi_of(rssi), run=run, number=number)
        auth = auth if auth.strip() and len(auth) <= _LABEL else ""
        if address is not None:
            return ApSeen.of(self._source, address=address, auth=auth, band="", **said)
        if number is None:
            return self._left_out("an access point had no usable address and no number")
        listed = ApListed.of(self._source, said_address="", **said)
        if listed is None or not auth:
            return listed
        # A listed row has no field for how a network is secured, and the target list shows it.
        return ParsedEvent("ap_found", {**listed.data, "encryption": auth}, line)

    def station(self, *, address: Mac | None, ap: str | None, rssi: str | None,
                run: int | None, number: int | None) -> ClientSeen | None:
        if address is None:
            return self._left_out("a station had no usable address")
        return ClientSeen.of(self._source, address=address, ap=Mac.of(ap), channel=None,
                             rssi=rssi_of(rssi), run=run, number=number)

    def bluetooth(self, *, address: str | None, name: str, rssi: str | None) -> BleSeen | None:
        mac = Mac.of(address)
        if mac is None:
            return self._left_out("a Bluetooth device had no usable address")
        return BleSeen.of(self._source, address=mac, address_type="", name=name[:_NAME],
                          name_hex=None, name_incomplete=len(name) > _NAME, label="",
                          rssi=rssi_of(rssi), company=None, appearance=None, seen_as="")

    def _left_out(self, what: str) -> None:
        if what not in self._told:
            self._told.add(what)
            log.warning("%s: a row for %s, so it is left out", self._source, what)


class Esp32DivProtocol(BaseProtocol):
    """Parser and command formatter for ESP32-DIV firmware."""

    def __init__(self) -> None:
        super().__init__()
        self._rows = Rows("esp32_div")
        # The stream omits row numbers. Keep the first position for each MAC so repeat sightings
        # cannot shift later rows.
        self._ap_index = 0
        self._ap_indices: dict[str, int] = {}
        self._sta_index = 0
        self._sta_indices: dict[str, int] = {}
        # A position means nothing without the run of the list it was given in.
        self._ap_run = 1
        self._sta_run = 1

    def reset_scan_index(self) -> None:
        """Reset the AP scan ordinals — call when the device's AP list is cleared
        (`clearlist -a`/reboot) so `select ap {index}` restarts at 0. Wired from the command sink;
        a UI-only Clear that never reaches the device must NOT call this."""
        self._ap_index = 0
        self._ap_indices.clear()
        self._ap_run += 1

    def reset_station_index(self) -> None:
        """Reset the station scan ordinals — call on `clearlist -s`/reboot. DIV keeps a separate
        station list, so `select sta {index}` restarts at 0 when the STATION list is cleared."""
        self._sta_index = 0
        self._sta_indices.clear()
        self._sta_run += 1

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

    # Stock cifertech ESP32-DIV prints debug and status lines. It has no general serial CLI, so
    # skip probes and serial controls. The serial fork has a separate driver.
    driver_type = "controlmap"

    def parse_line(self, line: str) -> Event | ParsedEvent | None:
        line = line.strip()
        if not line:
            return None

        m = _RE_AP.match(line) or _RE_AP_ALT.match(line)
        if m:
            return self._rows.access_point(
                line, address=Mac.of(m.group(2)), name=m.group(1).strip(), channel=m.group(3),
                rssi=m.group(4), auth=m.group(5) or "", run=self._ap_run,
                number=self._assign_ap_index(m.group(2)))

        m = _RE_STA.match(line) or _RE_STA_ALT.match(line)
        if m:
            return self._rows.station(
                address=Mac.of(m.group(1)), ap=m.group(2), rssi=m.group(3), run=self._sta_run,
                number=self._assign_sta_index(m.group(1)))

        m = _RE_BLE.match(line)
        if m:
            return self._rows.bluetooth(address=m.group(1), name=m.group(2).strip(),
                                        rssi=m.group(3))

        m = _RE_PMKID.match(line)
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
            return DeauthSent.of("esp32_div", target=m.group(1) or "")

        if _RE_BEACON.search(line):
            return BeaconFlood.of("esp32_div")

        m = _RE_PACKET.match(line)
        if m:
            return Packet.of("esp32_div", info=m.group(1).strip())

        m = _RE_SPECTRUM.match(line)
        if m:
            return Spectrum.of("esp32_div", channel=number_of(m.group(1)),
                               rssi=rssi_of(m.group(2)))

        m = _RE_NRF.match(line)
        if m:
            return NrfData.of("esp32_div", message=m.group(1).strip())

        m = _RE_VERSION.search(line)
        if m:
            return Version.of("esp32_div", version=m.group(1))

        m = _RE_SAVE.search(line)
        if m:
            return Save.of("esp32_div", message=m.group(1).strip())

        m = _RE_ERROR.match(line)
        if m:
            return self._rows.text(LineKind.ERROR, m.group(1).strip(), line)

        m = _RE_STATUS.match(line) or _RE_WIFI_STATUS.match(line) or _RE_BLE_STATUS.match(line)
        if m:
            return self._rows.text(LineKind.STATUS, m.group(1).strip(), line)

        return self._rows.text(LineKind.INFO, line, line)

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
