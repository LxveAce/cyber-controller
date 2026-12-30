"""ESP32-DIV serial-fork protocol.

Stock cifertech/ESP32-DIV is touch/button-only and speaks nothing over serial, so CC models it as a
``controlmap`` device (see ``esp32_div.py`` / the two-profile plan). This protocol is for the **ESP32-DIV
serial fork** — a fork that KEEPS the ESP32-DIV name (original firmware by cifertech; the serial CLI is the
only addition, authored by LxveAce, with cifertech's credits and MIT license carried forward). The fork adds
a line-based serial CLI: it answers with an ``ESP32-DIV serial/1`` identity banner and emits structured
``TAG key=val`` result lines.

The records are the stock DIV parser's, so the target pool and the analyzers fill the same way. The fork
prints its own ``idx`` for each target, which ``select ap/sta/ble <n>`` takes.
"""
from __future__ import annotations

import re

from src.protocols.base import BaseProtocol, CommandInfo, ParsedEvent
from src.protocols.esp32_div import DeauthSent, Packet, Rows
from src.protocols.events import Event, LineKind, Mac, number_of

# The serial marker distinguishes the fork from stock ESP32-DIV during identification.
_RE_IDENT = re.compile(r"ESP32-DIV\s+serial/\d", re.IGNORECASE)


def _fields(rest: str, name: str = "") -> dict[str, str]:
    """The ``key=value`` words of a result line, where the field *name* holds what a nearby
    network or device calls itself. A value is one word, and a word with no key is no field.

    A key's first value holds, so nothing a name says replaces a field the board printed
    before it. A name can also hold words that read as the fields the board prints after it.
    The board's own come last, so of those the last value holds.
    """
    pairs = [word.split("=", 1) for word in rest.split() if word.find("=") > 0]
    at = next((place for place, (key, _) in enumerate(pairs) if key == name), len(pairs))
    fields: dict[str, str] = {}
    for key, value in pairs[:at + 1] + pairs[:at:-1]:
        fields.setdefault(key, value)
    return fields


class _BoardList:
    """The numbers the board gave the rows of one of its lists, and the run they belong to."""

    def __init__(self) -> None:
        self.run = 1
        self._given: dict[int, Mac] = {}

    def restart(self) -> None:
        self.run += 1
        self._given.clear()

    def place(self, number: int | None, address: Mac | None) -> dict[str, int | None]:
        """The run and the number of a row, or neither when the board gave no number. A
        number that comes back with another address shows that the list started again."""
        if number is None:
            return {"run": None, "number": None}
        if address is not None:
            if self._given.get(number, address) != address:
                self.restart()
            self._given[number] = address
        return {"run": self.run, "number": number}


class Esp32DivSerialProtocol(BaseProtocol):
    """Parser + command catalog for the ESP32-DIV serial fork (keeps the ESP32-DIV name; original by
    cifertech, serial CLI added by LxveAce). Identity banner: ``ESP32-DIV serial/1``."""

    capabilities: "frozenset[str]" = frozenset({"wifi", "ble", "nrf24", "gps"})
    driver_type = "text-cli"

    def __init__(self) -> None:
        super().__init__()
        self._rows = Rows("esp32_div_serial")
        self._networks = _BoardList()
        self._stations = _BoardList()

    def reset_scan_index(self) -> None:
        """Start a new run of the network list. The ingestor calls it when a command it sent
        cleared that list or restarted the board."""
        self._networks.restart()

    def reset_station_index(self) -> None:
        """Start a new run of the station list, as ``reset_scan_index`` does of the networks."""
        self._stations.restart()

    @property
    def protocol_name(self) -> str:
        return "esp32-div-serial"

    def identify(self, line: str) -> bool:
        return bool(_RE_IDENT.match(line.strip()))

    def parse_line(self, line: str) -> Event | ParsedEvent | None:
        line = line.strip()
        if not line:
            return None

        # The identity/status banner (also the poll-safe `status` reply).
        if _RE_IDENT.match(line):
            return self._rows.text(LineKind.STATUS, line, line)

        tag, _, rest = line.partition(" ")
        tag = tag.upper()

        if tag == "AP":
            d = _fields(rest, "ssid")
            address = Mac.of(d.get("bssid"))
            return self._rows.access_point(
                line, address=address, name=d.get("ssid", ""), channel=d.get("ch"),
                rssi=d.get("rssi"), auth=d.get("enc", ""),
                **self._networks.place(number_of(d.get("idx")), address))
        if tag == "STA":
            d = _fields(rest)
            address = Mac.of(d.get("mac"))
            return self._rows.station(
                address=address, ap=d.get("ap"), rssi=d.get("rssi"),
                **self._stations.place(number_of(d.get("idx")), address))
        if tag == "BLE":
            d = _fields(rest, "name")
            return self._rows.bluetooth(address=d.get("mac"), name=d.get("name", ""),
                                        rssi=d.get("rssi"))
        if tag == "PMKID":
            d = _fields(rest)
            return ParsedEvent(
                event_type="pmkid_captured",
                data={"bssid": d.get("bssid", ""), "pmkid": d.get("pmkid", "")},
                raw=line,
            )
        if tag == "EAPOL":
            return ParsedEvent(
                event_type="handshake_captured",
                data={"bssid": _fields(rest).get("bssid", "")},
                raw=line,
            )
        if tag == "ATTACK":
            d = _fields(rest)
            # A started deauth registers as deauth activity; other attack tags are informational.
            if d.get("verb", "").startswith("deauth") and d.get("state") == "start":
                return DeauthSent.of("esp32_div_serial", target=d.get("target", ""))
        if tag == "PKT":
            return Packet.of("esp32_div_serial", info=rest.strip())

        # BLESPAM / JAM / anything else -> raw passthrough (surfaces in the serial monitor).
        return self._rows.text(LineKind.INFO, line, line)

    def get_commands(self) -> list[CommandInfo]:
        return [
            # Scanning and capture are passive.
            CommandInfo("scanwifi", "WiFi", "Scan for access points"),
            CommandInfo("scansta", "WiFi", "Scan for stations / clients"),
            CommandInfo("scanall", "WiFi", "Scan APs + stations"),
            CommandInfo("stopscan", "WiFi", "Stop the current scan"),
            CommandInfo("list ap", "WiFi", "List discovered access points"),
            CommandInfo("list sta", "WiFi", "List discovered stations"),
            CommandInfo("setch <ch>", "WiFi", "Set WiFi channel (1-14)", "ch"),
            CommandInfo("getch", "WiFi", "Get the current WiFi channel"),
            CommandInfo("hop start", "WiFi", "Start channel hopping"),
            CommandInfo("hop stop", "WiFi", "Stop channel hopping"),
            CommandInfo("sniff start", "Capture", "Start the packet sniffer"),
            CommandInfo("sniff stop", "Capture", "Stop the packet sniffer"),
            CommandInfo("pmkid start", "Capture", "Capture PMKID hashes"),
            CommandInfo("pmkid stop", "Capture", "Stop PMKID capture"),
            CommandInfo("handshake start", "Capture", "Capture WPA handshakes"),
            CommandInfo("handshake stop", "Capture", "Stop handshake capture"),
            CommandInfo("capture start", "Capture", "Start raw packet capture"),
            CommandInfo("capture stop", "Capture", "Stop raw packet capture"),
            CommandInfo("capture save", "Capture", "Save the capture to SD"),
            # Wi-Fi attacks require an authorized lab.
            CommandInfo("deauth", "Offensive", "Deauth the selected target", danger="lab-only"),
            CommandInfo("deauth all", "Offensive", "Deauth all discovered APs", danger="lab-only"),
            CommandInfo("beacon", "Offensive", "Beacon spam (random SSIDs)", danger="lab-only"),
            CommandInfo("beacon list", "Offensive", "Beacon spam from an SSID list", danger="lab-only"),
            CommandInfo("beacon target", "Offensive", "Clone the target AP's beacons", danger="lab-only"),
            CommandInfo("probe", "Offensive", "Probe-request flood", danger="lab-only"),
            CommandInfo("rickroll", "Offensive", "Rickroll beacon spam", danger="lab-only"),
            # Credential capture needs an explicit danger label.
            CommandInfo("evilportal start", "Offensive", "Captive-portal rogue AP + credential capture", danger="lab-only"),
            CommandInfo("evilportal clone <n>", "Offensive", "Clone the selected AP into the portal", "n", danger="lab-only"),
            CommandInfo("evilportal stop", "Offensive", "Stop the captive portal"),
            CommandInfo("stopattack", "Offensive", "Stop the current attack"),
            # Scanning is passive. Spam is restricted to the lab.
            CommandInfo("scanble", "BLE", "Scan for BLE devices"),
            CommandInfo("blestop", "BLE", "Stop the BLE scan"),
            CommandInfo("list ble", "BLE", "List discovered BLE devices"),
            CommandInfo("blespam", "Offensive", "BLE notification spam (all)", danger="lab-only"),
            CommandInfo("blespam apple", "Offensive", "BLE spam (Apple popups)", danger="lab-only"),
            CommandInfo("blespam samsung", "Offensive", "BLE spam (Samsung)", danger="lab-only"),
            CommandInfo("blespam google", "Offensive", "Google Fast Pair spam", danger="lab-only"),
            CommandInfo("blespam windows", "Offensive", "BLE spam (Windows Swift Pair)", danger="lab-only"),
            CommandInfo("blespam random", "Offensive", "BLE spam (random)", danger="lab-only"),
            CommandInfo("blespam sourapple", "Offensive", "BLE spam (SourApple crash payload)", danger="lab-only"),
            CommandInfo("nrf scan", "2.4GHz", "NRF24 device scan"),
            CommandInfo("nrf sniff", "2.4GHz", "NRF24 packet sniffing"),
            CommandInfo("nrf stop", "2.4GHz", "Stop NRF24 operations"),
            CommandInfo("nrf jam", "Offensive", "NRF24 channel jamming (inactive in this fork)", danger="illegal-tx"),
            # Selection alone is passive.
            CommandInfo("select ap <n>", "Target", "Select an AP by index", "n"),
            CommandInfo("select sta <n>", "Target", "Select a station by index", "n"),
            CommandInfo("select ble <n>", "Target", "Select a BLE device by index", "n"),
            CommandInfo("clear", "Target", "Clear all discovered targets"),
            # Storage operations are passive.
            CommandInfo("save", "Storage", "Save results to SD"),
            CommandInfo("save pcap", "Storage", "Save the capture as PCAP"),
            CommandInfo("save hashes", "Storage", "Save captured hashes"),
            CommandInfo("sd info", "Storage", "SD card status"),
            CommandInfo("sd ls", "Storage", "List SD card files"),
            # System queries are passive.
            CommandInfo("id", "System", "Print the ESP32-DIV serial identity banner"),
            CommandInfo("version", "System", "Firmware version"),
            CommandInfo("status", "System", "Current status (poll-safe)"),
            CommandInfo("stop", "System", "Stop all operations"),
            CommandInfo("reboot", "System", "Reboot the device", changes="restart"),
            CommandInfo("led <r> <g> <b>", "System", "Set the LED colour (0-255)", "r,g,b"),
            CommandInfo("led off", "System", "Turn the LED off"),
            CommandInfo("settings", "System", "Show settings"),
            CommandInfo("help", "System", "Show help"),
        ]

    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        if args:
            arg_str = " ".join(str(v) for v in args.values())
            return f"{cmd} {arg_str}"
        return cmd
