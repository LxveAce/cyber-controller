"""Marauder protocol — serial parser for ESP32 Marauder firmware."""

from __future__ import annotations

import re
import threading
from typing import Any

# A scan row is read by the extractor the wardrive log uses, so the shared target list and
# the wardrive CSV cannot come to disagree about what an access point row is. (wardrive
# imports only the standard library, so there is no import cycle.)
from src.core.wardrive import scan_row
from src.models.action import ActionCategory, TargetAction
from src.models.target import TargetType
from src.protocols.base import BaseProtocol, CommandInfo, ParsedEvent

# --- Regex patterns for Marauder serial output ---

_RE_AP = re.compile(
    # SSID capture bounded ({1,64}?) so a long line missing "BSSID:" can't drive O(n^2) regex
    # backtracking (the lazy dot and the trailing \s+ overlap on whitespace) and pin the serial
    # reader thread on a ~64 KiB un-terminated flush. A real SSID is <=32 octets.
    r"(?:AP|SSID):\s*(.{1,64}?)\s+"
    r"BSSID:\s*([\da-fA-F:]{17})\s+"
    r"Ch:\s*(\d+)\s+"
    r"RSSI:\s*(-?\d+)"
)

# An AP across SEPARATE lines, e.g.
#     ESSID: MyNet
#     BSSID: aa:bb:cc:dd:ee:ff
#      RSSI: -52
# Marauder prints this shape only as its answer to `info -a <n>` (WiFiScan.cpp:4882-4885 at
# v1.20.0), never for a scan. These anchored, single-field patterns feed the
# stateful accumulator in parse_line(). They are anchored so the live-scan one-liner
# ' Ch: 6  RSSI: -50  ESSID: MyNet' (which has NO BSSID) does NOT match any of them.
_RE_AP_ESSID = re.compile(r"^E?SSID:\s*(.*)$")
_RE_AP_BSSID = re.compile(r"^BSSID:\s*([\da-fA-F:]{17})\s*$")
_RE_AP_RSSI = re.compile(r"^RSSI:\s*(-?\d+)\s*$")
_RE_AP_CH = re.compile(r"^Ch(?:annel)?:\s*(\d+)\s*$")

_RE_CLIENT = re.compile(
    r"Client:\s*([\da-fA-F:]{17})\s+"
    r"AP:\s*([\da-fA-F:]{17})"
)

_RE_SCAN_COMPLETE = re.compile(r"Scan\s+(?:complete|finished)", re.IGNORECASE)
_RE_DEAUTH = re.compile(r"Deauth(?:entication)?\s+(?:sent|frame)", re.IGNORECASE)
_RE_BEACON = re.compile(r"Beacon\s+(?:spam|flood)", re.IGNORECASE)
_RE_PROBE = re.compile(r"Probe\s+(?:request|response)", re.IGNORECASE)
# Compatibility envelope: explicit address, name (empty or up to 256 characters), final RSSI.
# Split the fixed header from the final RSSI field. Overlapping whitespace/name matches can
# backtrack heavily even within the envelope cap when a malformed suffix follows many spaces.
_RE_BLE_HEADER = re.compile(
    r"^BLE:[ \t]*((?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2})[ \t]+"
    r"Name:",
)
_RE_BLE_RSSI = re.compile(r"-?[0-9]{1,3}")
_MAX_BLE_ENVELOPE_CHARS = 1024  # Bounds separator whitespace as well as the name before regex work.
# Marauder v1.15.1 (91724fd), WiFiScan.cpp and CommandLine.cpp: general BLE
# scan/list output reports a name OR address in one field, never both. Even a
# MAC-shaped label may be an advertised name, so it cannot identify a target.
_RE_BLE_LIVE_LABEL = re.compile(r"^(-?[0-9]{1,3})[ \t]+Device:[ \t]*")
_RE_BLE_LIST_LABEL = re.compile(r"^\[([0-9]{1,9})\]\[RSSI:(-?[0-9]{1,3})\][ \t]*")
# Where one live Bluetooth row ends and the next begins, in rows printed with no line end.
# Only a signal below nought marks it: without the minus sign, digits at the end of a name
# and the signal of the next row cannot be told apart.
_RE_BLE_NEXT_ROW = re.compile(r"(?=-[0-9]{1,3} Device: )")
_RE_KARMA = re.compile(r"Karma\s+(?:AP|attack)", re.IGNORECASE)
_RE_CHANNEL = re.compile(r"(?:Set|Changed)\s+channel\s+(\d+)", re.IGNORECASE)
_RE_STATUS = re.compile(r"^>\s*(.+)", re.MULTILINE)
_RE_ERROR = re.compile(r"(?:Error|FAIL|Failed):\s*(.*)", re.IGNORECASE)

# ── What ESP32 Marauder v1.20.0 (511bb36) prints, each matched over a whole line ──
# The source lines are in esp32_marauder/. A row is taken for what its own format says it is:
# a name inside a row never makes the row something else.
_MAC = r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}"
_SIGNAL_CHANNEL = r"(-?\d{1,3}) Ch: (\d{1,3})"
_RE_STATION_ROW = re.compile(                                             # WiFiScan.cpp:7791-7807
    rf"(?:\d{{1,6}}: )?(?:ap: ({_MAC}) -> sta: ({_MAC})|sta: ({_MAC}) -> ap: ({_MAC}))")
_RE_PROBE_ROW = re.compile(                                               # WiFiScan.cpp:9093-9103
    rf"{_SIGNAL_CHANNEL} Client: ({_MAC}) Requesting: ?(.*)")
_RE_DEAUTH_ROW = re.compile(rf"{_SIGNAL_CHANNEL} ({_MAC}) -> ({_MAC})")   # WiFiScan.cpp:9410-9415
_RE_EAPOL_ROW = re.compile(rf"Received EAPOL: ({_MAC})")                  # WiFiScan.cpp:10638-10643
_RE_ECHO = re.compile(r"#(.+)")                                           # CommandLine.cpp:270
_SCANALL_START = "Scanning for APs and Stations. Stop with stopscan"      # CommandLine.cpp:985-986
_BEACON_START = "StartingBeacon sniff. Stop with stopscan"                # CommandLine.cpp:252-255
_BLUETOOTH_START = "StartingBluetooth scan. Stop with stopscan"           # :252-255, 1391
_STOP_LINE = "Stopping WiFi tran/recv"                                    # CommandLine.cpp:392
# The stop line does not come directly behind the echo of stopscan: a build with a screen
# prints the size of its display buffer first (WiFiScan.cpp:3352), and rows that were on the
# way come in between.
_STOP_WITHIN_LINES = 8
# A scan of the network the board has joined (CommandLine.cpp:1557-1660). startScanFromCLI
# prints "Starting", the scan's name and ". Stop with stopscan" (:252-255), and only when the
# scan does start: a board that has joined no network echoes the command and prints nothing.
_PING_START = "StartingPing Scan. Stop with stopscan"                     # :1560
_ARP_START = "StartingARP Scan. Stop with stopscan"                       # :1566
_SERVICE_START = "Startingport scan. Stop with stopscan"                  # :1658
_OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
_IPV4 = rf"(?:{_OCTET}\.){{3}}{_OCTET}"
_RE_PORTS_START = re.compile(rf"StartingSelected: ({_IPV4})\. Stop with stopscan")   # :1630-1631
#: The services `portscan -s` takes and the TCP port each stands for (WiFiScan.cpp:11744-11757).
NET_SERVICES = {"ssh": 22, "telnet": 23, "smtp": 25, "dns": 53, "http": 80, "https": 443,
                "rdp": 3389}
# The board's own lease, printed at the start of each such scan (WiFiScan.cpp:2372-2379).
_RE_NET_SELF = re.compile(rf"(?:(IP address|Gateway|Netmask): ({_IPV4})|MAC: ({_MAC}))")
_NET_SELF_FIELDS = {"IP address": "ip", "Gateway": "gateway", "Netmask": "netmask", None: "mac"}
_RE_NET_HOST = re.compile(_IPV4)                                # WiFiScan.cpp:11677, 11732, 11766
_RE_NET_PORT = re.compile(rf"({_IPV4}): (\d{{1,5}})")           # WiFiScan.cpp:11791, 11807
_RE_NET_PROGRESS = re.compile(rf"Checking IP: ({_IPV4}) Port: (\d{{1,5}})")   # :11785-11788
_RE_IP_LIST_ROW = re.compile(rf"\[(\d{{1,5}})\] ({_IPV4})")     # CommandLine.cpp:1717
_MAX_PORT = 65535
_RE_STATION_HEADING = re.compile(r"\[(\d{1,5})\] (.*) (-?\d{1,3}):")      # CommandLine.cpp:1743
_RE_STATION_ENTRY = re.compile(rf"\[(\d{{1,5}})\] ({_MAC})( \(selected\))?")   # :1748-1754
# Rows that carry a name from the air and nothing this parser gives a type: list rows,
# Pwnagotchi and detector rows, a loaded access point (CommandLine.cpp:1683-1765,
# WiFiScan.cpp:8050, 8416, 8702, 4183). They stay plain output whatever the name says.
_RE_LABEL_ROW = re.compile(r"(?:\[\d{1,9}\]|Name: |Pwnd #: |MAC: |Got: )")
# The two bytes scanall prints behind a name (WiFiScan.cpp:7653-7661), ending a line that is no
# whole row: the tail of a row whose name held a line end, alone or behind the rest of the name.
_RE_ROW_TAIL = re.compile(r"(?:.* )?[0-9A-F]{2} [0-9A-F]{2}")
# What the board prints as its answer to `info -a <n>`: these lines in this order, with nothing
# between, as the reader hands them over once their leading spaces are gone (WiFiScan.cpp:4882-4909
# at v1.20.0, 4904-4931 at v1.21.0). The prompt follows, with no line end. The name and the brand
# come from the air.
_INFO_ANSWER = tuple(re.compile(line) for line in (
    r"ESSID:(?: .*)?",
    rf"BSSID: (?P<bssid>{_MAC})",
    r"Channel: (?P<channel>\d{1,3})",
    r"RSSI: -?\d{1,3}",
    r"Frames: \d+",
    r"Stations: \d+",
    r"Brand:(?: .*)?",
    r"Complete EAPOL: (?:TRUE|FALSE)",
    r"Security: (?:Open|WEP|WPA|WPA2|WPA3|WPA/WPA2 Mixed|WPA2 Enterprise|WPA3 Enterprise|WAPI"
    r"|Unknown)",
))
# The only echo of an `info -a <n>` whose n the app reads as the board does. The board splits a
# command at every single space, keeps the empty word between two, and reads the word after -a as
# a number that is 0 for whatever it cannot read (CommandLine.cpp:90-128, 1768-1774). It keeps 16
# bits of that number (RunAPInfo, WiFiScan.cpp:4871), so a greater one is another network's.
# A longer run of digits is never read as a number: int() refuses one of thousands.
_INFO_NUMBER = r"[0-9]{1,5}"
_RE_INFO_ASKED = re.compile(rf"info -a ({_INFO_NUMBER})")
_RE_INFO_NUMBER = re.compile(_INFO_NUMBER)
_MAX_INFO_NUMBER = 65535
_MAX_NAME = 32       # a network name is at most 32 octets
_SENT_KEPT = 8       # commands remembered while their echo is awaited
_ECHO_WITHIN_LINES = 64   # the echo comes at once, behind at most the rows already on the way


def _is_station(mac: str) -> bool:
    """False for a group address. The firmware prints multicast receivers as stations."""
    return not int(mac[:2], 16) & 1


def _is_info_a(words: list[str]) -> bool:
    """An `info -a` command, with or without a number. Any other `info` is about the board."""
    return words[:1] == ["info"] and "-a" in words


def _info_number(words: list[str]) -> int | None:
    """The n of an `info -a <n>` command, or None when the word is not one to five ASCII digits.
    The board takes the word after the first ``-a`` (CommandLine.cpp:1768-1774)."""
    if not _is_info_a(words):
        return None
    number = words[words.index("-a") + 1:][:1]
    return int(number[0]) if number and _RE_INFO_NUMBER.fullmatch(number[0]) else None


class MarauderProtocol(BaseProtocol):
    """Parser and command formatter for ESP32 Marauder firmware.

    Covers the full Marauder v0.13+ serial command set (70+ commands)
    grouped by category.
    """

    def __init__(self) -> None:
        super().__init__()
        # Accumulator for the multi-line AP record (see _parse). Holds the fields of the AP
        # currently being read across separate serial lines, or None when no record is in
        # progress.
        self._ap_record: dict[str, Any] | None = None
        # The number an access point has in the firmware's own list, which `select -a <n>`
        # takes. The firmware prints no number on a scan row, so it is counted here, and only
        # while the count can be right: from the line that shows the list was started again
        # (see _restart) until a command changes the list in a way no line shows.
        self._ap_index = 0
        self._ap_indices: dict[str, int] = {}
        self._ap_names: dict[int, str] = {}
        # Every address the board's list in front of the parser gave a number to, kept when the
        # numbers go, until a new list begins. Only the board's own row names such a network.
        self._listed: set[str] = set()
        self._numbering = False
        # Why the numbers of the list went, until the next scanall start (see numbers_not_sure).
        self._doubt = ""
        self._row_doubt = False
        self._row_doubt_count = 0
        # Commands the host sent and has not yet seen echoed, each with the count of lines
        # read when it was sent and the text as written, and the command whose echo was the
        # last line but one.
        # The sender's thread adds to the list and the reader's thread takes from it.
        self._lines = 0
        self._sent: list[tuple[str, int]] = []
        self._sent_lock = threading.Lock()
        self._echo = ""
        # True after a sniffbeacon start: its rows have no capability bytes and are not in
        # the list. Otherwise a row is read as scanall prints it.
        self._beacon_rows = False
        # Lines left in which the board may say that it stopped, after the echo of a stopscan.
        self._stop_lines = 0
        # The scan of its network the board was seen to start and not seen to stop: "ping",
        # "arp", "service" or "ports". The firmware prints nothing when such a scan is
        # finished, so this stays until the board says it stopped or started something else.
        self._net = ""
        # A `list -i` listing is being read.
        self._ip_listing = False
        # A `list -c` listing is being read, and the heading it is under: (number, name).
        self._listing = False
        self._station_list: tuple[int, str] | None = None
        # The number of an `info -a <n>` whose answer is being read, and its lines read so far.
        self._answer: int | None = None
        self._answer_lines: list[re.Match[str]] = []

    def note_command(self, command: str) -> None:
        """The host is about to write *command* to the board.

        The board echoes each command it takes. Only a line that follows the echo of a
        command the host really sent may change what this parser believes about the board's
        list. A name from the air can put any text on a line. It cannot make the host send.

        This is called before the write. The echo can be read before the write returns."""
        super().note_command(command)
        norm = " ".join(command.strip().lower().split())
        if norm:
            with self._sent_lock:
                self._sent = (self._sent + [(norm, self._lines, command.strip())])[-_SENT_KEPT:]

    def forget_command(self, command: str) -> None:
        """Take back the newest note of *command*: it was not written after all."""
        super().forget_command(command)
        norm = " ".join(command.strip().lower().split())
        with self._sent_lock:
            for at in range(len(self._sent) - 1, -1, -1):
                if self._sent[at][0] == norm:
                    del self._sent[at]
                    return

    def reset_scan_index(self) -> None:
        """Forget every number. Called when the board's list was cleared or it rebooted. No
        number is given again until the board is seen to start its list (see _restart)."""
        self._ap_index = 0
        self._ap_indices.clear()
        self._ap_names.clear()
        self._listed = set()
        self._numbering = False

    def _restart(self, cause: str, raw: str, *, numbering: bool) -> ParsedEvent:
        """The board's access point list starts again from nothing."""
        self.reset_scan_index()
        self._ap_record = None
        self._numbering = numbering
        if numbering:
            self._doubt = ""
            self._row_doubt = False
        return ParsedEvent(event_type="ap_list_restarted", data={"cause": cause}, raw=raw)

    def _not_sure(self, why: str, raw: str) -> ParsedEvent:
        """The count and the board's list may differ from here on, so every number goes. The
        networks that had one are still in the board's list."""
        listed = self._listed
        event = self._restart("not_sure", raw, numbering=False)
        self._listed = listed
        event.data["why"] = why
        self._doubt = why
        return event

    def numbers_not_sure(self) -> str:
        """Why no number of the board's list is given: "line_end", "row_without_bytes",
        "listed_twice" or "added", the last sign seen. "" while numbers are given, and until
        a sign is seen. It stays until the next scanall start."""
        return self._doubt

    def number_check_doubt(self) -> tuple[bool, int]:
        """An unkept row in this scan, and how many this parser has seen in its lifetime."""
        return self._row_doubt, self._row_doubt_count

    def _numbers_stand(self) -> bool:
        """Numbers are given, or some given ones may still be in use."""
        return self._numbering or bool(self._ap_indices)

    def _assign_index(self, bssid: str, *, listed: bool = True, name: str = "") -> int | None:
        """The number of *bssid* in the board's list, or None when it cannot be known.
        *listed* is False for a row that shows an access point without adding it to the list."""
        # Key lower-cased: Marauder prints a BSSID in different case across paths (AP-scan lines vs
        # the client line's AP MAC), so an un-normalized key would miss a known AP and drop the
        # client's `select -a` deauth. Matches the codebase `.lower()` MAC convention.
        key = bssid.lower()
        existing = self._ap_indices.get(key)
        if existing is not None or not (self._numbering and listed):
            return existing
        idx = self._ap_index
        self._ap_indices[key] = idx
        self._listed.add(key)
        self._ap_names[idx] = name
        self._ap_index += 1
        return idx

    @staticmethod
    def _ap_event(raw: str, bssid: str, ssid: str, index: int | None = None,
                  **fields: Any) -> ParsedEvent:
        """An access point sighting, with its number only when that is known."""
        data: dict[str, Any] = {"ssid": ssid, "bssid": bssid, **fields}
        if index is not None:
            data["index"] = index
        return ParsedEvent(event_type="ap_found", data=data, raw=raw)

    @property
    def protocol_name(self) -> str:
        return "marauder"

    capabilities = frozenset({"ble", "deauth", "gps", "wifi"})

    # ── Parsing ──────────────────────────────────────────────────────

    def parse_line(self, line: str) -> ParsedEvent | None:
        """Parse a single Marauder serial output line.

        The firmware prints its prompt with no line end (CommandLine.cpp:87), so the next
        record can arrive behind a ``> ``. That record is read as itself. A prompt with only
        plain text behind it is a status line, as before."""
        line = line.strip()
        if not line:
            return None
        self._lines += 1
        rest = line[1:].lstrip() if line.startswith(">") else ""
        if not rest:
            return self._parse(line)
        event = self._parse(rest)
        if event is None or event.event_type == "info":
            return ParsedEvent(event_type="status", data={"message": rest}, raw=line)
        event.raw = line
        return event

    def frames(self, line: str) -> list[str]:
        """The records in one line from the reader.

        A build with no screen prints a live Bluetooth row with no line end
        (WiFiScan.cpp:1455-1469). Its rows arrive run together, in front of whatever the board
        ends a line with next, which is the echo of a command when the host has just sent one.
        They are cut where a signal and ``Device: `` begin. A name that holds such text is cut
        there too. That costs a wrong label and no more: these rows name no device.
        """
        body = line.strip()
        prompt = body.startswith(">")
        rows = body[1:].lstrip() if prompt else body
        if not _RE_BLE_LIVE_LABEL.match(rows):
            return [line]
        parts = [part for part in _RE_BLE_NEXT_ROW.split(rows) if part]
        echo = self._echo_behind(parts[-1], len(parts))
        if echo:
            parts[-1:] = [parts[-1][:-len(echo)], echo]
        if len(parts) == 1:
            return [line]
        if prompt:
            parts[0] = "> " + parts[0]
        return parts

    def _echo_behind(self, row: str, rows: int) -> str:
        """The echo of a command the host sent and has not seen echoed, when *row* ends with
        it. The *rows* in front of it were printed before it, however many they are, so they
        do not count against how soon an echo has to come."""
        with self._sent_lock:
            for at in (found for found, char in enumerate(row) if char == "#"):
                norm = " ".join(row[at + 1:].strip().lower().split())
                for index, (sent, _when, written) in enumerate(self._sent):
                    if sent == norm and at > 0:
                        self._sent[index] = (sent, self._lines + rows, written)
                        return row[at:]
        return ""

    def _echoed(self, command: str) -> str:
        """Take the echo of *command*, if the host sent it a moment ago: the command as the host
        wrote it, or "" when it did not send it."""
        norm = " ".join(command.strip().lower().split())
        with self._sent_lock:
            for at, (sent, when, written) in enumerate(self._sent):
                if sent == norm and self._lines - when <= _ECHO_WITHIN_LINES:
                    self._sent = self._sent[at + 1:]    # it, and the older ones never echoed
                    return written
        return ""

    def _state_line(self, line: str) -> ParsedEvent | None:
        """Lines that say what the board is doing with its list. Each needs the echo of a
        command the host sent in front of it."""
        plain = ParsedEvent(event_type="info", data={"message": line}, raw=line)
        echo = _RE_ECHO.fullmatch(line)
        if echo:
            command = " ".join(echo.group(1).strip().lower().split())
            written = self._echoed(command)
            self._echo = command if written else ""
            self._listing = self._echo == "list -c"
            self._ip_listing = self._echo == "list -i"
            self._station_list = None
            words = self._echo.split()
            unsure = self._info_echo(echo.group(1), written)
            self._stop_lines = _STOP_WITHIN_LINES if words[:1] == ["stopscan"] else 0
            # RunClearAPs empties the list, and a reboot loses it (WiFiScan.cpp:4442).
            if words[:1] == ["clearlist"] and "-a" in words[1:]:
                return self._restart("clearlist", line, numbering=False)
            if words[:1] == ["reboot"]:
                self._net = ""
                return self._restart("reboot", line, numbering=False)
            # Both append to the list, with no row the count could follow
            # (CommandLine.cpp:1996-2099, WiFiScan.cpp:4166-4219).
            if words[:1] in (["add"], ["load"]) and "-a" in words[1:] and self._numbers_stand():
                return self._not_sure("added", line)
            if unsure is not None:
                return ParsedEvent(event_type="ap_info_not_sure", data=unsure, raw=line)
            return plain        # an echo is never anything else, whatever text follows the #
        confirmed, self._echo = self._echo, ""
        stopping, self._stop_lines = self._stop_lines, max(0, self._stop_lines - 1)
        answer = self._info_line(line)
        if answer is not None:
            return answer
        if line == _STOP_LINE and stopping:
            self._stop_lines = 0
            self._net = ""
            return ParsedEvent(event_type="scan_stopped", data={}, raw=line)
        started = self._net_start(line, confirmed.split())
        if started is not None:
            self._net = started["scan"]
            return ParsedEvent(event_type="net_scan_started", data=started, raw=line)
        if line == _SCANALL_START and confirmed == "scanall":
            # RunAPScan deletes the list and starts a new one (WiFiScan.cpp:4410). The
            # firmware prints this line only when it does start: while another scan runs it
            # echoes the command and does nothing (CommandLine.cpp:759).
            self._beacon_rows = False
            self._net = ""
            return self._restart("scanall", line, numbering=True)
        if line == "active" and confirmed.split()[:1] == ["recon"]:
            # A Recon mission starts the list again and then drops stale entries, moving the
            # ones after them, with no line to follow (ReconMission.cpp:125, 238-266). So no
            # number can be trusted until the next scanall.
            self._beacon_rows = False
            self._net = ""
            return self._restart("recon", line, numbering=False)
        if line == _BEACON_START and confirmed == "sniffbeacon":
            self._beacon_rows = True
            self._net = ""
        if line == _BLUETOOTH_START and confirmed == "sniffbt":
            # Printed only when the scan does start. While another one runs the board echoes
            # the command and does nothing (CommandLine.cpp:759).
            self._net = ""
            return ParsedEvent(event_type="scan_started", data={"scan": "bluetooth"}, raw=line)
        return None

    @staticmethod
    def _net_start(line: str, words: list[str]) -> dict[str, Any] | None:
        """The scan of its network the board says it started, when *line* is the start line
        that answers the command *words*.

        The firmware looks for each flag anywhere in the command. ``-t`` with ``-a`` is every
        port of the address with that number in its list. Without ``-t``, ``-s`` and a service
        it knows is that service's port across the subnet (CommandLine.cpp:1617-1660)."""
        if words[:1] == ["pingscan"]:
            return {"scan": "ping"} if line == _PING_START else None
        if words[:1] == ["arpscan"]:
            return {"scan": "arp"} if line == _ARP_START else None
        if words[:1] != ["portscan"]:
            return None
        if "-t" in words:
            selected = _RE_PORTS_START.fullmatch(line) if "-a" in words else None
            return {"scan": "ports", "address": selected.group(1)} if selected else None
        # The first -s is the one the firmware reads, and the word behind it is the service.
        at = words.index("-s") if "-s" in words else len(words)
        service = words[at + 1] if at + 1 < len(words) else ""
        if line == _SERVICE_START and service in NET_SERVICES:
            return {"scan": "service", "service": service, "port": NET_SERVICES[service]}
        return None

    def _ip_list_line(self, line: str) -> ParsedEvent | None:
        """`list -i`: the addresses the board's last sweep found, each with its number in the
        board's list (CommandLine.cpp:1715-1718). `portscan -a -t` takes that number."""
        if not self._ip_listing:
            return None
        row = _RE_IP_LIST_ROW.fullmatch(line)
        if row is None:
            self._ip_listing = False        # the listing is over
            return None
        return ParsedEvent(event_type="net_list_row", raw=line,
                           data={"index": int(row.group(1)), "ip": row.group(2)})

    def _net_line(self, line: str) -> ParsedEvent | None:
        """A line of a scan of the joined network, while the board is known to run one.

        A bare address is a host that answered: a ping in a ping sweep, an ARP request in the
        two others that print one. ``address: port`` is a TCP port that took a connection.
        Outside such a scan these lines are plain output."""
        if not self._net:
            return None
        own = _RE_NET_SELF.fullmatch(line)
        if own:
            return ParsedEvent(event_type="net_self", raw=line, data={
                _NET_SELF_FIELDS[own.group(1)]: own.group(2) or own.group(3)})
        if self._net != "ports" and _RE_NET_HOST.fullmatch(line):
            return ParsedEvent(event_type="net_host_up", raw=line, data={
                "ip": line, "by": "ping" if self._net == "ping" else "arp"})
        port = _RE_NET_PORT.fullmatch(line) if self._net in ("service", "ports") else None
        if port and 1 <= int(port.group(2)) <= _MAX_PORT:
            return ParsedEvent(event_type="net_port_open", raw=line, data={
                "ip": port.group(1), "port": int(port.group(2))})
        progress = _RE_NET_PROGRESS.fullmatch(line) if self._net == "ports" else None
        if progress and 1 <= int(progress.group(2)) <= _MAX_PORT:
            return ParsedEvent(event_type="net_progress", raw=line, data={
                "ip": progress.group(1), "port": int(progress.group(2))})
        return None

    def _info_echo(self, text: str, written: str) -> dict[str, int] | None:
        """What an echo does to the reading of an answer to `info -a`. *text* is the echo as the
        board printed it behind the #, *written* the command of the app's it echoes, or "".

        The echo ends the answer being read. The echo of an `info -a` the app wrote starts the
        reading of its own only when the app wrote `info -a` and plain digits and the board
        echoed just that (see _RE_INFO_ASKED). Any other form the app wrote is answered for a
        number the app cannot know, so it gives an ap_info_not_sure that names no number.
        Gives the data of an ap_info_not_sure, or None.

        The board prints no echo inside its own answer. So an echo of an `info -a` while an
        answer is being read leaves that answer's number unsure. Once a line of the answer was
        read, the echo cannot be the board's either: it starts no reading, and the number it
        names is unsure too, whether or not it took a note. An echo of an `info -a` that took
        no note makes its number unsure: one of two echoes was not the board's, and nothing
        tells which."""
        reading = self._answer
        broken = reading is not None and bool(self._answer_lines)
        self._answer, self._answer_lines = None, []
        words = text.lower().split()
        if not _is_info_a(words):
            return None
        unsure, said = [reading], False
        if written and not broken:
            asked = _RE_INFO_ASKED.fullmatch(text) if text == written else None
            number = int(asked.group(1)) if asked else None
            if number is not None and number <= _MAX_INFO_NUMBER:
                # No line of the answer reaches the record of the multi-line form. So it is
                # empty whenever the reading ends, and the address of a broken answer finds no
                # older name to be paired with.
                self._answer, self._ap_record = number, None
            else:
                said = True
        else:
            unsure.append(_info_number(words))
        numbers = list(dict.fromkeys(number for number in unsure if number is not None))
        return dict(zip(("index", "also"), numbers)) if numbers or said else None

    def _info_line(self, line: str) -> ParsedEvent | None:
        """A line of the answer to `info -a <n>` (see _INFO_ANSWER), read only behind the echo
        of one the app sent. The answer gives n, the address and the channel as one ap_info, at
        its last line. The first line that is not the answer's next ends the reading, and
        nothing is given for n: a row of a running scan between two lines is enough for that.

        An ap_info is the board's own only when nothing that prints from the air ran between
        the write and the answer, and this parser does not know whether something did. A name
        of 32 bytes or less cannot write the echo and the answer one after the other, as the
        board prints its row text before and behind every name. A longer name could, if the
        radio passes one. And lines already on their way when the app wrote can arrive between
        the write and the board's echo."""
        if self._answer is None:
            return None
        read = _INFO_ANSWER[len(self._answer_lines)].fullmatch(line)
        if read is None:
            self._answer = None
            return None
        self._answer_lines.append(read)
        if len(self._answer_lines) < len(_INFO_ANSWER):
            return ParsedEvent(event_type="info", data={"message": line}, raw=line)
        number, self._answer = self._answer, None
        fields = {key: value for each in self._answer_lines
                  for key, value in each.groupdict().items()}
        return ParsedEvent(event_type="ap_info", raw=line, data={
            "index": number, "bssid": fields["bssid"].lower(), "channel": int(fields["channel"])})

    def _station_list_line(self, line: str) -> ParsedEvent | None:
        """`list -c`: a heading per access point, then its stations (CommandLine.cpp:1739-1759).
        A heading has a number and a name and no address, so it names an access point only
        when both agree with one this parser numbered itself."""
        if not self._listing:
            return None
        heading = _RE_STATION_HEADING.fullmatch(line)
        if heading:
            self._station_list = (int(heading.group(1)), heading.group(2))
            return ParsedEvent(event_type="info", data={"message": line}, raw=line)
        entry = _RE_STATION_ENTRY.fullmatch(line) if self._station_list else None
        if entry is None or not _is_station(entry.group(2)):
            self._listing = False       # the listing is over
            self._station_list = None
            return None
        number, name = self._station_list
        data: dict[str, Any] = {"client_mac": entry.group(2), "station_index": int(entry.group(1))}
        if entry.group(3):
            data["selected"] = True
        if number in self._ap_names and self._ap_names[number] == name.strip()[:_MAX_NAME]:
            data["ap_mac"] = next(mac for mac, at in self._ap_indices.items() if at == number)
            data["index"] = number
        return ParsedEvent(event_type="client_found", data=data, raw=line)

    def _firmware_row(self, line: str) -> ParsedEvent | None:
        """A row in one of the firmware's own formats, or None."""
        m = _RE_STATION_ROW.fullmatch(line)
        if m:
            ap_mac, station = (m.group(1), m.group(2)) if m.group(1) else (m.group(4), m.group(3))
            if not _is_station(station) or not _is_station(ap_mac):
                return ParsedEvent(event_type="info", data={"message": line}, raw=line)
            data: dict[str, Any] = {"client_mac": station, "ap_mac": ap_mac}
            index = self._ap_indices.get(ap_mac.lower())
            if index is not None:
                data["index"] = index
            return ParsedEvent(event_type="client_found", data=data, raw=line)
        m = _RE_PROBE_ROW.fullmatch(line)
        if m:
            return ParsedEvent(event_type="probe_request", raw=line, data={
                "mac": m.group(3), "ssid": m.group(4)[:_MAX_NAME], "rssi": int(m.group(1)),
                "channel": int(m.group(2))})
        m = _RE_DEAUTH_ROW.fullmatch(line)
        if m:
            # Two addresses of one frame. The firmware does not say which is the access point.
            return ParsedEvent(event_type="deauth_detected", raw=line, data={
                "source": m.group(3), "destination": m.group(4), "rssi": int(m.group(1)),
                "channel": int(m.group(2))})
        m = _RE_EAPOL_ROW.fullmatch(line)
        if m:
            # One frame was seen. That is not a handshake, and the address is the sender's.
            return ParsedEvent(event_type="eapol_frame", data={"mac": m.group(1)}, raw=line)
        # An access point row is read by the extractor the wardrive log shares, so the two
        # cannot come to disagree about what one is.
        row = scan_row(line, capability_bytes=not self._beacon_rows)
        if row is not None:
            bssid = str(row["bssid"])
            if row["kept"] and bssid in self._ap_indices:
                # The board prints a network once a list (WiFiScan.cpp:7567, 7580).
                return self._not_sure("listed_twice", line)
            if not row["kept"]:
                self._row_doubt = True
                self._row_doubt_count += 1
            if self._numbering and not (row["kept"] or self._beacon_rows):
                # Its name held a line end, or the board did not keep it (:7631). The numbers
                # given so far are still the board's own: it printed this row after theirs.
                self._numbering = False
                self._doubt = "row_without_bytes"
            ssid = str(row["ssid"])
            index = self._assign_index(bssid, listed=bool(row["kept"]), name=ssid)
            return self._ap_event(line, bssid, ssid, index, rssi=row["rssi"],
                                  channel=row["channel"], name_incomplete=not row["kept"])
        if _RE_LABEL_ROW.match(line):
            return ParsedEvent(event_type="info", data={"message": line}, raw=line)
        return None

    def _parse(self, line: str) -> ParsedEvent | None:
        """One line with no prompt in front of it.

        The firmware's own formats come first, each over the whole line. The forms older
        builds printed follow. AP discovery in the older multi-line form is STATEFUL: each AP
        came as separate ESSID / BSSID / RSSI lines (with an optional Ch line), gathered in
        ``self._ap_record`` and emitted once complete."""
        # First, because it also uses an echo up: only the line directly behind the echo of a
        # command may be that command's start line. A Bluetooth row is such a line in between.
        state = self._state_line(line)
        if self._numbers_stand() and _RE_ROW_TAIL.fullmatch(line) and scan_row(line) is None:
            return self._not_sure("line_end", line)
        if state is not None:
            return state

        # Recognize the outer record before searching its untrusted label for AP,
        # client or capture text. These observations carry no actionable address.
        live = _RE_BLE_LIVE_LABEL.match(line)
        listed = None if live else _RE_BLE_LIST_LABEL.match(line)
        if live or listed:
            match = live or listed
            label = line[match.end():].strip()
            return ParsedEvent(
                event_type="ble_observation",
                data={
                    "label": label[:256],
                    "rssi": int(live.group(1) if live else listed.group(2)),
                    "reported_index": None if live else int(listed.group(1)),
                    "format": "live" if live else "list",
                    "label_truncated": len(label) > 256,
                    "addressable": False,
                },
                raw=line,
            )

        # A clear explicit BLE envelope owns the whole line, including malformed records. Never
        # search its name for Client/Handshake/AP events, or promote BLE text inside a real AP name.
        if line.startswith("BLE:"):
            if len(line) > _MAX_BLE_ENVELOPE_CHARS or "\r" in line or "\n" in line:
                return None
            header = _RE_BLE_HEADER.match(line)
            suffix = line.rfind("RSSI:")
            if header is None or suffix <= header.end() or line[suffix - 1] not in " \t":
                return None
            name = line[header.end():suffix].strip(" \t")
            signal = line[suffix + 5:].lstrip(" \t")
            if len(name) > 256 or _RE_BLE_RSSI.fullmatch(signal) is None:
                return None
            rssi = int(signal)
            if not -128 <= rssi <= 127:
                return None
            return ParsedEvent(
                event_type="ble_found",
                data={"mac": header.group(1), "name": name.strip(), "rssi": rssi},
                raw=line,
            )

        for read in (self._station_list_line, self._ip_list_line, self._net_line,
                     self._firmware_row):
            event = read(line)
            if event is not None:
                return event

        # The two forms below are printed by no Marauder of v1.12.3, v1.15.1, v1.20.0 or v1.21.0
        # as a scan: only a name from the air can make them there (see _old_form).
        # AP discovered — legacy single-line form (kept for back-compat / other tools).
        # Explicit BLE envelopes are already handled above. Preserve the existing client exclusion;
        # BLE-shaped text occurring inside an AP's own name must not suppress that AP.
        m = _RE_AP.search(line)
        if m and not _RE_CLIENT.search(line):
            return self._old_form(line, m.group(2), m.group(1).strip(),
                                  channel=int(m.group(3)), rssi=int(m.group(4)))

        # AP discovered — multi-line form. Accumulate
        # ESSID -> BSSID -> RSSI (+ optional Ch) into one record, emitting
        # ap_found only when BSSID + RSSI have both been seen for this ESSID.
        m = _RE_AP_ESSID.match(line)
        if m:
            # A fresh ESSID line starts a new record (drops any incomplete one).
            self._ap_record = {"ssid": m.group(1).strip()}
            return ParsedEvent(event_type="info", data={"message": line}, raw=line)

        m = _RE_AP_BSSID.match(line)
        if m and self._ap_record is not None:
            self._ap_record["bssid"] = m.group(1)
            done = self._complete_ap(line)
            return done if done is not None else ParsedEvent(
                event_type="info", data={"message": line}, raw=line
            )

        m = _RE_AP_CH.match(line)
        if m and self._ap_record is not None:
            self._ap_record["channel"] = int(m.group(1))
            return ParsedEvent(event_type="info", data={"message": line}, raw=line)

        m = _RE_AP_RSSI.match(line)
        if m and self._ap_record is not None:
            self._ap_record["rssi"] = int(m.group(1))
            done = self._complete_ap(line)
            return done if done is not None else ParsedEvent(
                event_type="info", data={"message": line}, raw=line
            )

        # Client discovered
        m = _RE_CLIENT.search(line)
        if m:
            ap_mac = m.group(2)
            data = {"client_mac": m.group(1), "ap_mac": ap_mac}
            # "Deauth Client's AP" runs `select -a {index}`. Marauder can only deauth by AP, so the
            # client is acted on through its own AP's scan ordinal. Attach it only when that AP was
            # seen this scan (so the index is real); an unknown AP leaves it unset and the resolver
            # drops the action rather than firing `select -a` on a guessed/wrong AP.
            ap_idx = self._ap_indices.get(ap_mac.lower())  # match _assign_index's lower-cased key
            if ap_idx is not None:
                data["index"] = ap_idx
            return ParsedEvent(
                event_type="client_found",
                data=data,
                raw=line,
            )

        # Scan complete
        if _RE_SCAN_COMPLETE.search(line):
            return ParsedEvent(event_type="scan_complete", raw=line)

        # Deauth sent
        if _RE_DEAUTH.search(line):
            return ParsedEvent(event_type="deauth_sent", raw=line)

        # Beacon spam
        if _RE_BEACON.search(line):
            return ParsedEvent(event_type="beacon_spam", raw=line)

        # Probe
        if _RE_PROBE.search(line):
            return ParsedEvent(event_type="probe_activity", raw=line)

        # Karma
        if _RE_KARMA.search(line):
            return ParsedEvent(event_type="karma_event", raw=line)

        # Channel change
        m = _RE_CHANNEL.search(line)
        if m:
            return ParsedEvent(
                event_type="channel_changed",
                data={"channel": int(m.group(1))},
                raw=line,
            )

        # No Marauder prints a handshake line or a saved-file line, so none is read: only a name
        # from the air could print one.

        # Error
        m = _RE_ERROR.search(line)
        if m:
            return ParsedEvent(
                event_type="error",
                data={"message": m.group(1).strip()},
                raw=line,
            )

        # Generic prompt / status
        m = _RE_STATUS.match(line)
        if m:
            return ParsedEvent(
                event_type="status",
                data={"message": m.group(1).strip()},
                raw=line,
            )

        # Unrecognised but non-empty
        return ParsedEvent(event_type="info", data={"message": line}, raw=line)

    def _complete_ap(self, raw: str) -> ParsedEvent | None:
        """The network of the in-progress record (see _old_form) iff the record is complete.

        Complete = an ESSID record exists and both BSSID and RSSI have been
        captured. (Channel is optional and included when present.) Resets the
        accumulator on emit so the next ESSID starts a fresh record.
        """
        rec = self._ap_record
        if rec is not None and "ssid" in rec and "bssid" in rec and "rssi" in rec:
            fields = {"rssi": rec["rssi"]}
            if "channel" in rec:
                fields["channel"] = rec["channel"]
            self._ap_record = None
            return self._old_form(raw, rec["bssid"], rec["ssid"], **fields)
        return None

    def _old_form(self, raw: str, bssid: str, ssid: str, **fields: Any) -> ParsedEvent:
        """A network in a form no Marauder prints as a scan, so it gives no number. A name from
        the air can write such lines, and the target list takes the name it brings for the
        address. So for an address the board's list holds, only the board's own row names the
        network, and the line is plain output."""
        if bssid.lower() in self._listed:
            return ParsedEvent(event_type="info", data={"message": raw}, raw=raw)
        return self._ap_event(raw, bssid, ssid, **fields)

    # ── Commands ─────────────────────────────────────────────────────

    def get_commands(self) -> list[CommandInfo]:
        """Return the Marauder v1.12.3 serial command set grouped by category."""
        return [
            # ---- Scanning ----
            # v1.12.3 removed scanap/scansta; the combined scan is 'scanall'.
            CommandInfo("scanall", "Scanning", "Scan for APs and stations (combined)"),
            CommandInfo("packetcount", "Scanning", "Passive per-channel packet-rate monitor"),
            CommandInfo("stopscan", "Scanning", "Stop current scan"),
            CommandInfo("list -a", "Scanning", "List discovered APs"),
            CommandInfo("list -s", "Scanning", "List saved network names"),
            CommandInfo("list -c", "Scanning", "List stations by access point"),
            # v1.14.0 added `list -b` (Bluetooth). Source-verified.
            CommandInfo("list -b", "Scanning", "List discovered Bluetooth devices"),
            CommandInfo("clearlist -a", "Scanning", "Clear AP list"),
            CommandInfo("clearlist -s", "Scanning", "Clear station list"),
            # Manually add a target to the list (h:111 ADD_CMD; SAFE list-management).
            CommandInfo("add -a -b <mac>", "Scanning", "Add an AP to the list by BSSID", "mac"),
            CommandInfo("add -c -b <mac> -ap <idx>", "Scanning",
                        "Add a client (by MAC) to an AP index", "mac idx"),
            # ---- Network (LAN recon after joining an AP; CommandLine.h @ v1.12.3) ----
            # join connects marauder to an AP; the scans then enumerate that LAN (recon).
            CommandInfo("join -a <idx> -p <pwd>", "Network", "Join an AP by index + password",
                        "index password"),
            CommandInfo("pingscan", "Network", "Ping-sweep the joined LAN"),
            CommandInfo("arpscan", "Network", "ARP-scan the joined LAN (add -f for full)"),
            CommandInfo("portscan -s <service>", "Network",
                        "Port-scan a service (ssh/telnet/dns/http/smtp/https/rdp) across the LAN",
                        "service"),
            # ---- Selection ----
            CommandInfo("select -a <idx>", "Selection", "Select AP by index", "idx"),
            CommandInfo("select -s <idx>", "Selection", "Select station by index", "idx"),
            CommandInfo("select -a all", "Selection", "Select all APs"),
            CommandInfo("select -s all", "Selection", "Select all stations"),
            # Marauder has no `deselect` verb (checked CommandLine.h); use `clearlist -a/-s` above.
            # The old `deselect -a/-s` entries were phantom (the device ignored them).
            # ---- Attack ----
            CommandInfo("attack -t deauth", "Offensive", "Deauthentication attack on selected"),
            CommandInfo("attack -t deauth -c <ch>", "Offensive", "Deauth on a channel", "ch"),
            CommandInfo("attack -t beacon -l", "Offensive", "Beacon spam (AP list)"),
            CommandInfo("attack -t beacon -r", "Offensive", "Beacon spam (random SSIDs)"),
            CommandInfo("attack -t beacon -a", "Offensive", "Beacon spam (rickroll SSIDs)"),
            CommandInfo("attack -t probe", "Offensive", "Probe request flood"),
            CommandInfo("attack -t rickroll", "Offensive", "Rickroll beacon attack"),
            # More real attack subtypes (ATTACK_TYPE_* h:93-97); the "attack" keyword gates them,
            # explicit danger= makes it belt-and-suspenders.
            CommandInfo("attack -t funny", "Offensive", "Beacon spam (funny SSIDs)", danger="lab-only"),
            CommandInfo("attack -t badmsg", "Offensive", "Malformed-frame (bad-msg) attack",
                        danger="lab-only"),
            CommandInfo("attack -t sae", "Offensive", "WPA3 SAE-commit flood", danger="lab-only"),
            CommandInfo("attack -t csa", "Offensive", "Channel-switch-announcement attack",
                        danger="lab-only"),
            CommandInfo("attack -t quiet", "Offensive", "802.11 Quiet-element attack",
                        danger="lab-only"),
            CommandInfo("attack -t sleep", "Offensive", "Force-sleep (power-save) attack",
                        danger="lab-only"),
            CommandInfo("stopscan", "Offensive", "Stop current attack"),
            # ---- Evil Portal ----
            # Real Marauder verbs (CommandLine.cpp EVIL_PORTAL_CMD: -c start [-w <html>] / sethtml /
            # setap). A rogue captive-portal that harvests creds. stopscan (above) is the cease.
            # reset/ack are firmware no-op stubs; sethtmlstr streams HTML over serial, so neither
            # is a button here.
            CommandInfo("evilportal -c start", "Offensive", "Start the captive-portal attack",
                        danger="lab-only"),
            CommandInfo("evilportal -c setap <idx>", "Offensive", "Set portal target AP by index",
                        "idx", danger="lab-only"),
            CommandInfo("evilportal -c sethtml <file>", "Offensive", "Set the portal HTML from SD",
                        "file", danger="lab-only"),
            # ---- Sniffing ----
            CommandInfo("sniffbeacon", "Sniffing", "Sniff beacon frames"),
            CommandInfo("sniffdeauth", "Sniffing", "Sniff deauth frames"),
            CommandInfo("sniffpmkid", "Sniffing", "Sniff PMKID frames"),
            # RX-only: WIFI_SCAN_PWN is a WIFI_MODE_NULL promiscuous monitor of Pwnagotchi beacons
            # (no arg parsing, no esp_wifi_80211_tx). The old "sniff-then-deauth" label was a
            # firmware-mislabel that wrongly gated it (verified vs WiFiScan.cpp RunPwnScan).
            CommandInfo("sniffpwn", "Sniffing", "Passively sniff Pwnagotchi beacons/handshakes"),
            CommandInfo("sniffraw", "Sniffing", "Raw 802.11 packet sniffing"),
            # Passive frame sniffers, siblings of the above (CommandLine.h @ v1.12.3, no args).
            CommandInfo("sniffprobe", "Sniffing", "Sniff probe-request frames"),
            CommandInfo("sniffsae", "Sniffing", "Sniff WPA3 SAE-commit frames"),
            CommandInfo("sniffpinescan", "Sniffing", "Sniff Pinescan (Pwnagotchi) frames"),
            CommandInfo("sniffmultissid", "Sniffing", "Sniff multi-SSID (Karma-probe) frames"),
            CommandInfo("stopscan", "Sniffing", "Stop sniffing"),
            # ---- SSID list ----
            # v1.12.3: add/generate live under 'ssid -a' (-n name / -g count).
            CommandInfo("ssid -a -n <name>", "SSID", "Add named SSID to list", "name"),
            CommandInfo("ssid -r <idx>", "SSID", "Remove SSID by index", "idx"),
            CommandInfo("ssid -a -g <count>", "SSID", "Generate random SSIDs", "count"),
            # (removed phantom `ssid -l` / `ssid -c`: SSID_CMD parses only -a/-g/-n/-r — both no-op,
            #  verified vs ESP32Marauder CommandLine.cpp:1744-1780 @ v1.12.3)
            # ---- Channel ----
            CommandInfo("channel -s <ch>", "Channel", "Set Wi-Fi channel", "ch"),
            CommandInfo("channel", "Channel", "Show current channel"),
            # ---- Settings ----
            CommandInfo("settings", "Settings", "Show current settings"),
            CommandInfo("settings -s <key> enable", "Settings", "Enable a setting by key", "key"),
            CommandInfo("settings -s <key> disable", "Settings", "Disable a setting by key", "key"),
            CommandInfo("reboot", "Settings", "Reboot the device"),
            CommandInfo("update -s", "Settings", "Update firmware from SD card"),
            CommandInfo("brightness -s <level>", "Settings", "Set brightness 0-9 (-c cycles)",
                        "level"),
            # ---- GPS (all SAFE reads; CommandLine.h @ v1.12.3) ----
            CommandInfo("gpsdata", "GPS", "Show GPS data"),
            CommandInfo("nmea", "GPS", "Show raw NMEA data"),
            # gps queries ONE field (distinct from gpsdata's full dump).
            CommandInfo("gps -g <field>", "GPS",
                        "Query one GPS field (fix/sat/lon/lat/alt/date/accuracy/text/nmea)",
                        "field"),
            CommandInfo("gpspoi -s", "GPS", "GPS POI marker: -s start / -m mark / -e end", "s|m|e"),
            CommandInfo("wardrivepoi <label>", "GPS", "Tag a GPS POI during a wardrive", "label"),
            # gpstracker logs the DEVICE's own path to GPX (distinct from the POI markers above).
            CommandInfo("gpstracker -c <start|stop>", "GPS",
                        "Start/stop a GPX track log of the device's own path", "start|stop"),
            # ---- BLE ----
            CommandInfo("sniffbt", "BLE", "Scan / sniff for BLE devices"),
            CommandInfo("sniffbt -t airtag", "BLE", "Sniff for AirTag / tracker beacons"),
            # Device-type BLE detectors (cpp:989/993/996; passive scans, SAFE like the airtag one).
            CommandInfo("sniffbt -t flipper", "BLE", "Sniff for Flipper Zero devices"),
            CommandInfo("sniffbt -t flock", "BLE", "Sniff for Flock (ALPR) BLE"),
            CommandInfo("sniffbt -t meta", "BLE", "Sniff for Meta / Ray-Ban BLE"),
            CommandInfo("sniffskim", "BLE", "BLE skimmer detection"),
            # Explicit danger= (defense-in-depth): the "spam" keyword gates these today, but the
            # flag keeps them gated if that keyword changes or the verb is renamed.
            CommandInfo("blespam -t sourapple", "Offensive", "BLE spam (Apple / SourApple)",
                        danger="lab-only"),
            CommandInfo("blespam -t applejuice", "Offensive", "BLE spam (Apple Juice)",
                        danger="lab-only"),
            CommandInfo("blespam -t samsung", "Offensive", "BLE spam (Samsung)", danger="lab-only"),
            CommandInfo("blespam -t google", "Offensive", "BLE spam (Google Fast Pair)",
                        danger="lab-only"),
            CommandInfo("blespam -t windows", "Offensive", "BLE spam (Windows Swift Pair)",
                        danger="lab-only"),
            CommandInfo("blespam -t flipper", "Offensive", "BLE spam (Flipper)", danger="lab-only"),
            CommandInfo("blespam -t all", "Offensive", "BLE spam (all vendors)", danger="lab-only"),
            # spoofat / findmy carry no danger keyword, so the explicit danger= is what gates them.
            CommandInfo("spoofat -t <idx>", "Offensive", "Spoof a selected AirTag (by index)",
                        "idx", danger="lab-only"),
            CommandInfo("findmy -t <idx>", "Offensive", "Trigger FindMy sound on a selected AirTag (by index)",
                        "idx", danger="lab-only"),
            CommandInfo("stopscan", "BLE", "Stop BLE operation"),
            # ---- Karma ----
            # Real form is `karma -p <index>` (HELP_KARMA_CMD:141); bare `karma` and `karma -s` both
            # no-op — dispatch reads only -p (CommandLine.cpp:566-571 @ v1.12.3).
            CommandInfo("karma -p <idx>", "Offensive", "Karma evil-twin AP (by index)", "idx"),
            # ---- MAC spoof (MAC_CMD_A..D h:107-110; active MAC forge -> lab-only) ----
            # randapmac/randstamac carry no danger keyword, so the explicit danger= gates them.
            CommandInfo("randapmac", "Offensive", "Randomize the AP MAC", danger="lab-only"),
            CommandInfo("randstamac", "Offensive", "Randomize the station MAC", danger="lab-only"),
            CommandInfo("cloneapmac -a <idx>", "Offensive", "Clone a scanned AP's MAC by index",
                        "idx", danger="lab-only"),
            CommandInfo("clonestamac -s <idx>", "Offensive", "Clone a scanned station MAC by index",
                        "idx", danger="lab-only"),
            # ---- Wardrive ----
            # (removed phantom `wardrive -s`: fw stop-arg is commented out; stop via `stopscan`)
            CommandInfo("wardrive", "Wardrive", "Start wardriving (GPS required)"),
            # v1.14.0 added `upload` (send wardrive logs to wardriver.app / WiGLE).
            CommandInfo("upload -d <wdg/wigle/both>", "Wardrive",
                        "Upload saved wardrive logs (wardriver.app / WiGLE / both)", "dest"),
            # ---- Signal Strength ----
            # The signal-strength fox-hunt verb is version-split: `sigmon` on <=v1.13.x, RENAMED to
            # `foxhunt` (-b BLE / -w Wi-Fi) in v1.14.0 (SIGSTREN_CMD). BOTH offered so either
            # firmware works (the wrong one just errors; older-fw keeps sigmon). Source-verified
            # vs justcallmekoko/ESP32Marauder (HW-unverified).
            CommandInfo("sigmon", "Signal", "Signal-strength fox-hunt (Marauder <=v1.13.x)"),
            CommandInfo("foxhunt -b", "Signal", "Fox-hunt a BLE device by RSSI (v1.14.0+)"),
            CommandInfo("foxhunt -w", "Signal", "Fox-hunt a Wi-Fi target by RSSI (v1.14.0+)"),
            CommandInfo("mactrack", "Signal", "Track a selected MAC by RSSI (proximity/fox-hunt)"),
            # ---- System / Misc ----
            CommandInfo("info", "System", "Show firmware info"),
            CommandInfo("help", "System", "Show help text"),
            CommandInfo("save", "System", "Save settings to flash"),
            CommandInfo("load", "System", "Load settings from flash"),
            # v1.15.x machine-protocol + SPIFFS backup verbs (CommandLine.cpp:516-575 @ v1.15.1,
            # source-verified, HW-unverified). All SAFE: device-local filesystem + info,
            # no RF. restorespiffs overwrites the device's SPIFFS from the SD backup and reboots on
            # success (the firmware calls ESP.restart()), so it's labeled but not danger-gated.
            CommandInfo("protocolinfo", "System", "Query firmware machine-protocol + backup capabilities"),
            CommandInfo("backupspiffs", "System", "Back up the device SPIFFS (config/data) to SD"),
            CommandInfo("backupstatus", "System", "Report SPIFFS backup status / inspection"),
            CommandInfo("restorespiffs", "System",
                        "Restore device SPIFFS from an SD backup (device reboots on success)"),
            CommandInfo("ls <dir>", "System", "List a directory on the SD card", "dir"),
            CommandInfo("led -s <hexcolor>", "System", "Set LED colour (hex, e.g. FF0000)", "hexcolor"),
        ]

    # ── Formatting ───────────────────────────────────────────────────

    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        """Format a command string for serial transmission."""
        if args:
            parts = [cmd]
            for key, val in args.items():
                parts.append(f"-{key}" if len(key) == 1 else f"--{key}")
                parts.append(str(val))
            return " ".join(parts)
        return cmd

    # ── Auto-detection ───────────────────────────────────────────────

    def identify(self, line: str) -> bool:
        """Return True if line looks like Marauder output.

        Markers must be Marauder-SPECIFIC — a shared token misfingerprints a sibling firmware during
        auto-detect (detect_firmware scores each protocol's identify() over the same 'help' reply and the
        first-registered protocol wins ties). So the old broad tokens are gone: 'scanap' is a GhostESP
        command (Marauder v1.12.3 renamed it 'scanall'), and 'BSSID:'/'Deauth sent' also appear verbatim in
        GhostESP / ESP32-DIV output. Rely on tokens only Marauder prints: its banner and 'scanall'/'sniffpmkid'.
        """
        markers = (
            "Marauder",
            "ESP32 Marauder",
            "WiFi Scan",
            "scanall",
            "sniffpmkid",
        )
        return any(m in line for m in markers)


# --- Target actions: what this protocol can do to each target type ---

# `select -a <n>` turns a network's mark over rather than setting it, and the attacks go to every
# marked network (CommandLine.cpp, ESP32Marauder v1.20.0). The app does not read the marks.
_SELECT_SWITCHES = ("Marauder's select switches this network's mark. If it was marked before, it "
                    "is unmarked, and the attack goes to every network still marked.")

#: Said with every action that sends the board a number. The board acts on its own list, which
#: the app's count can miss (a name over 32 bytes, an add that failed after its row was printed,
#: a scan started on the board's screen), so the app asks the board first. The answer prints a
#: name from the air before the address, so an answer that names the network is not sure.
NUMBER_NOTE = ("The board acts on its own number {index}. Before the action, the app asks the "
               "board which network that is (info -a {index}) and sends nothing more if the board "
               "names another network or gives no whole answer. A device nearby can write the "
               "board's answer, so an answer that names this network is not sure.")
#: The question written before an action by number: the board prints the network it holds at
#: that number, its address among it (WiFiScan.cpp:4880-4910). It transmits nothing. The number
#: is always one the app counted in the board's list (see NUMBER_NOTE for what that misses).
NUMBER_CHECK = "info -a {index}"
#: How long the app listens for the answer to NUMBER_CHECK, in seconds. The board prints it at
#: once, nine lines; the rest is room for rows that were already on their way.
NUMBER_CHECK_WAIT_S = 1.5

TARGET_ACTIONS: dict[TargetType, list[TargetAction]] = {
    TargetType.AP: [
        TargetAction("Deauth AP", "attack -t deauth",
                     "Disconnect all clients from this AP. " + _SELECT_SWITCHES,
                     ActionCategory.ATTACK, requires_selection=True,
                     pre_commands=["select -a {index}"], chain_events=["deauth_detected"]),
        # Quoted, as Marauder splits a line at spaces outside quotes; it has no escape for a quote.
        TargetAction("Beacon Clone", "attack -t beacon -l",
                     "Adds this network's name to the board's SSID list, then spams every name in "
                     "that list, including ones added before.",
                     ActionCategory.ATTACK, pre_commands=['ssid -a -n "{ssid}"'], refuse_value='"'),
        TargetAction("Sniff PMKID", "sniffpmkid", "Capture PMKID handshakes on this channel", ActionCategory.CAPTURE, pre_commands=["channel -s {channel}"]),
        TargetAction("Monitor Channel", "sniffraw", "Raw-sniff all traffic on this AP's channel", ActionCategory.MONITOR, pre_commands=["channel -s {channel}"]),
        TargetAction("Probe Flood", "attack -t probe",
                     "Flood probe requests for this SSID. " + _SELECT_SWITCHES,
                     ActionCategory.ATTACK, requires_selection=True,
                     pre_commands=["select -a {index}"]),
        TargetAction("Rickroll Beacon", "attack -t rickroll", "Broadcast rickroll beacon spam", ActionCategory.ATTACK),
        TargetAction("Evil Portal", "evilportal -c start",
                     "Spin up a captive-portal clone of this AP to harvest credentials. It leaves "
                     "this network marked, so a later attack that uses the marks includes it.",
                     ActionCategory.ATTACK, pre_commands=["evilportal -c setap {index}"]),
        TargetAction("Wardrive Log", "wardrive", "Start wardrive logging (requires GPS)", ActionCategory.SCAN),
    ],
    TargetType.CLIENT: [
        TargetAction("Deauth Client's AP", "attack -t deauth",
                     "Disconnect every client of this client's access point. Marauder deauths "
                     "by access point, not by client. " + _SELECT_SWITCHES,
                     ActionCategory.ATTACK, requires_selection=True,
                     pre_commands=["select -a {index}"]),
        TargetAction("Track Client", "sniffbeacon", "Sniff beacons to track this client's probes", ActionCategory.MONITOR),
    ],
    TargetType.BLE: [
        TargetAction("BLE Track", "sniffbt -t airtag", "Sniff for tracker/AirTag beacons", ActionCategory.MONITOR),
        TargetAction("BLE Skimmer Scan", "sniffskim", "Scan for BLE credit card skimmers", ActionCategory.SCAN),
    ],
}


# --- Unified Action Broadcast capability map (verb -> (pre_commands, command)).
# Commands are each firmware's NATIVE realization; absent verb == device skipped. ---
from src.core.broadcast import BroadcastVerb  # noqa: E402  (bottom import avoids a cycle)

BROADCAST_CAPABILITIES = {
    BroadcastVerb.FIND_APS:           ((), "scanall"),
    BroadcastVerb.SCAN_STATIONS:      ((), "scanall"),
    BroadcastVerb.BLE_SCAN:           ((), "sniffbt"),
    BroadcastVerb.CAPTURE_HANDSHAKES: ((), "sniffpmkid"),
    BroadcastVerb.DEAUTH_ALL:         (("select -a all",), "attack -t deauth"),
    BroadcastVerb.BEACON_SPAM:        ((), "attack -t beacon -r"),
    BroadcastVerb.BLE_SPAM:           ((), "blespam -t all"),
    BroadcastVerb.STOP_ALL:           ((), "stopscan"),
}
