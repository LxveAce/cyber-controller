"""Serial parser for GhostESP firmware."""

from __future__ import annotations

import re
import threading
import typing
from collections.abc import Callable
from dataclasses import dataclass

from src.models.action import ActionCategory, TargetAction
from src.models.target import TargetType
from src.protocols.base import BaseProtocol, CommandInfo, ParsedEvent
from src.protocols.events import (
    ApSeen,
    BleSeen,
    Event,
    Length,
    LineKind,
    Mac,
    TextLine,
    channel_of,
    number_of,
    record,
    rssi_of,
)

# The name this module's records are built under. Event.of refuses the dash of `protocol_name`.
_SOURCE = "ghost_esp"
# The most a record keeps of a name, of a band and of the word for how a network is secured.
_NAME_KEPT, _BAND_KEPT, _SECURITY_KEPT = 64, 32, 160
# Text that runs to the line's end. The serial reader cuts a line with no end at the same length.
_Said = typing.Annotated[str, Length(0, 65536)]


@record
class NamesFromTheAir(Event):
    """A line that may be a name the board heard, not a line it composed."""

    OLD = "info"
    OLD_KEYS = {"text": "message", "names_from_the_air": "names_from_the_air"}
    text: _Said
    names_from_the_air: bool = True


@record
class CommandEchoed(Event):
    """A command the app wrote, as the board's console typed it back."""

    OLD = "command_echo"
    OLD_KEYS = {"command": "command"}
    command: _Said


@record
class ListRestarted(Event):
    """The echo of a command that starts the board's list again, whose write had failed: the board
    read it after all. The old name has the target list drop this port's numbers."""

    OLD = "ap_list_restarted"
    OLD_KEYS = {"command": "command"}
    command: _Said


@record
class DeauthHeard(Event):
    """A deauthentication frame the board heard. None is an address that does not read as one:
    the frame is still worth an alert."""

    OLD = "deauth_detected"
    OLD_KEYS = {"address": "bssid"}
    address: Mac | None


@record
class BeaconFlood(Event):
    """The board's line on a beacon flood."""

    OLD = "beacon_flood"


@record
class PortalSaid(Event):
    """What the board says its portal did, in its own word."""

    OLD = "evil_portal"
    OLD_KEYS = {"action": "action"}
    action: _Said


@record
class PositionFix(Event):
    """Where the board's receiver says it is, in degrees."""

    OLD = "gps_fix"
    OLD_KEYS = {"lat": "lat", "lon": "lon"}
    lat: float
    lon: float


@record
class CardSaid(Event):
    """The board's line on its SD card."""

    OLD = "sd_event"
    OLD_KEYS = {"text": "message"}
    text: _Said


# Stop the SSID at the first pipe. Overlapping whitespace matches can stall the reader when the
# delimiter is missing. The caller trims the result. This older format supplies no row number.
_RE_AP = re.compile(
    r"SSID:([^|]+?)\|\s*BSSID:\s*([\da-fA-F:]{17})\s*\|\s*"
    r"CH:\s*(\d+)\s*\|\s*RSSI:\s*(-?\d+)"
)

_RE_PROBE = re.compile(
    r"Probe\s+from\s+([\da-fA-F:]{17})\s+for\s+['\"](.+?)['\"]",
    re.IGNORECASE,
)

_RE_DEAUTH = re.compile(
    r"Deauth\s+(?:detected|frame)\s+.*?([\da-fA-F:]{17})",
    re.IGNORECASE,
)

_RE_BEACON_SPAM = re.compile(r"Beacon\s+flood", re.IGNORECASE)
_RE_EVIL_PORTAL = re.compile(r"Evil\s+Portal\s+(\w+)", re.IGNORECASE)
_RE_CAPTURE = re.compile(
    r"Captured\s+(\w+)\s*:\s*(.*)",
    re.IGNORECASE,
)
# Limit the name to prevent excessive backtracking on lines missing RSSI. A BLE GAP name fits in
# 248 bytes. GhostESP Revival documents this single-line form but its current scanners print
# multiline records. Check older hardware before dropping support. Only the whole line counts,
# and its last RSSI is the record's: the name is the device's own text.
_RE_BLE = re.compile(
    r"BLE\s+Device:\s*([\da-fA-F:]{17})\s+Name:(.{1,255}?)\s+RSSI:\s*(-?\d+)"
)
# Lines the board prints whole around a name another device chose: a probe request
# (callbacks.c:4268), the access point of a station (station_scan.c:267-279) and a Flipper's
# name (flipper_scan.c). Such a line that no open record takes is plain output, and its name
# is not searched for the older one-line forms.
_RE_NAME_ROW = re.compile(
    r"Probe Req: [\da-fA-F:]{17} -> [\da-fA-F:]{17} for(?: .*)?|Associated AP: .*,|Name: .*")
_RE_STATUS = re.compile(r"\[Ghost(?:ESP)?\]\s*(.*)", re.IGNORECASE)
_RE_ERROR = re.compile(r"(?:ERR|Error):\s*(.*)", re.IGNORECASE)
# Reject malformed coordinates here so float() cannot interrupt parsing.
_RE_GPS = re.compile(r"GPS:\s*Lat=(-?\d+(?:\.\d+)?)\s+Lon=(-?\d+(?:\.\d+)?)", re.IGNORECASE)
_RE_SD = re.compile(r"SD:\s*(.*)", re.IGNORECASE)

_MAC = r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}"


@dataclass(frozen=True)
class _Field:
    """One whole line of a record the board prints over several lines, and the key its value
    is kept under. The fields of a record come in the board's order; one that is not needed
    may be left out."""
    line: re.Pattern
    key: str
    read: Callable[[str], object] = str
    needed: bool = True


@dataclass
class _Record:
    """A record the board has begun to print: what builds its row from what it holds and the
    line that completed it, what it holds, the fields to come."""
    build: Callable[[dict, str], Event | ParsedEvent | None]
    data: dict
    fields: tuple[_Field, ...]


# An access point of `scanap` or `list -a` is one call (v2.2.2 ap_scan.c:147-151, 913-920):
# "[<n>] SSID: <ssid>," then BSSID, RSSI and Channel, each line whole; the name is cleaned to
# printable characters. The board's [n] is the place `select -a <n>` takes. The scan ends with the
# prompt, which has no line end, so the record is given on its Channel line. A C5 or C6 then prints
# Band and Security (with PMF when it is required) and any board the vendor, each in a call of its
# own (ap_scan.c:155-213); each of them gives the access point again with that field.
_RE_AP_START = re.compile(r"\[(\d+)\] SSID: (.*),")
_AP_FIELDS = (
    _Field(re.compile(rf"BSSID: ({_MAC}),"), "bssid"),
    _Field(re.compile(r"RSSI: (-?\d+),"), "rssi", int),
    _Field(re.compile(r"Channel: (\d+),"), "channel", int),
    _Field(re.compile(r"Band: (.+),"), "band", needed=False),
    _Field(re.compile(r"Security: (\S+)"), "encryption", needed=False),
    _Field(re.compile(r"PMF: (.+)"), "pmf", needed=False),
    _Field(re.compile(r"Vendor: (.+)"), "vendor", needed=False),
)

# A handshake is one call (v2.2.2 callbacks.c:1371-1372):
# "Handshake found!\nAP=<mac>\nPair=<Mx>/<My>" with the mac in small letters and each message
# M1 to M4 or M?. Probe requests print the name a phone sent at the end of a line
# (callbacks.c:4268), so nothing but the three whole lines counts.
_HANDSHAKE_START = "Handshake found!"
_HANDSHAKE_FIELDS = (
    _Field(re.compile(rf"AP=({_MAC})"), "ap_mac"),
    _Field(re.compile(r"Pair=([^\s/]+/[^\s/]+)"), "pair"),
)

# A station is one call (station_scan.c:267-279): "[<n>] Station MAC: <MAC>," when listed, or
# "New Station:" and "Station: <MAC>," when found during a scan (station_scan.c:544), then the
# vendor, the access point's name, its address and its vendor, each line whole.
_RE_LISTED_STATION = re.compile(rf"\[(\d+)\] Station MAC: ({_MAC}),")
_NEW_STATION = "New Station:"
_STATION_TAIL = (
    _Field(re.compile(r"Associated AP: (.*),"), "ap_ssid"),
    _Field(re.compile(rf"AP BSSID: ({_MAC}),"), "ap_mac"),
    _Field(re.compile(r"AP Vendor: (.*)"), "ap_vendor"),
)
_LISTED_STATION_FIELDS = (_Field(re.compile(r"Station Vendor: (.*),"), "vendor"), *_STATION_TAIL)
_NEW_STATION_FIELDS = (
    _Field(re.compile(rf"Station: ({_MAC}),"), "client_mac"),
    _Field(re.compile(r"STA Vendor: (.*),"), "vendor"),
    *_STATION_TAIL,
)

# Flipper and AirTag records end with RSSI. Both are passive BLE sightings. The former includes
# a name and the latter includes the total seen.
_RE_FLIPPER_START = re.compile(
    r"^\[(\d+)\]\s*(White|Black|Transparent)?\s*Flipper\s+Found", re.IGNORECASE)
_RE_AIRTAG_START = re.compile(
    r"^\[(\d+)\]\s*AirTag\s+Found(?:\s*\(Total:\s*(\d+)\))?", re.IGNORECASE)
_RE_TRK_MAC = re.compile(r"^MAC:\s*([\da-fA-F:]{17})", re.IGNORECASE)
_RE_TRK_NAME = re.compile(r"^Name:\s*([^,\n]*)", re.IGNORECASE)
_RE_TRK_RSSI = re.compile(r"^RSSI:\s*(-?\d+)\s*dBm", re.IGNORECASE)

# While `pineap` runs the board prints, twice, up to five names one transmitter sent, each up to
# 32 bytes and raw but for trailing spaces and line ends, joined by ", " behind "SSIDs (<n>): "
# (callbacks.c:112, 3196-3228, 3234-3255, 3322-3343). Names with line ends write whole lines
# there, and the ", " gives each the comma a row's line ends in. So from that line on no line is
# read as the board's own until more bytes have passed than the names and their joins can hold.
_RE_NAMES_PRINT = re.compile(r"SSIDs \(([1-5])\): ?(.*)")
_NAME_MOST = 32

# The prompt is `ghost> ` or the name a person set and `> `, the name in colour codes unless colour
# is off (cmd_shell.c:150-160); the console echoes a typed command behind it on the same line
# (serial_manager.c:937-992), and what the board prints after a command starts behind it too.
# `hostname` takes 1 to 31 letters, digits, '_' or '-', and `color` a number up to 255
# (cmd_shell.c:205-211, 602, 610-635).
_RE_PROMPT = re.compile(r"(?:\x1b\[38;5;\d{1,3}m)?[A-Za-z0-9_-]{1,31}(?:\x1b\[0m)?> ")
_NOTES_KEPT = 8   # commands the app wrote whose echo has not been read yet

# AP positions kept for station lookups. A long scan near rotating BSSIDs must not grow it forever.
_MAX_AP_POSITIONS = 2048

# Commands whose handler empties or replaces the board's access point list (v2.2.2): `scanap`
# (ap_scan.c:362-366, with a time wifi_manager.c:4325, live wifi_manager.c:3872-3873), `scanall` and
# `sweep` (cmd_scan.c:339, 93, both the timed scan), `stopscan` (cmd_wifi.c:65 to
# wifi_manager.c:2860-2893) and `reboot` (cmd_system.c:145). The board takes a command's name in
# either case (commandline.c:232).
_EMPTIES_THE_LIST = frozenset({"scanap", "scanall", "sweep", "stopscan", "reboot"})


def _kept(name: str | None) -> dict[str, object]:
    """The name fields of a sighting: as much of *name* as a record keeps, and if it was cut."""
    if name is None:
        return {"name": None, "name_incomplete": False}
    return {"name": name[:_NAME_KEPT], "name_incomplete": len(name) > _NAME_KEPT}


def _whole(text: str, most: int) -> str:
    """*text*, or empty when it is longer than its field: the start of it would read as another."""
    return text if len(text) <= most else ""


def _device(address: str, name: str | None, rssi: int, seen_as: str = "") -> BleSeen | None:
    return BleSeen.of(_SOURCE, address=Mac.of(address), address_type="", **_kept(name),
                      name_hex=None, label="", rssi=rssi_of(rssi), company=None, appearance=None,
                      seen_as=seen_as)


class GhostESPProtocol(BaseProtocol):
    """Parser and command formatter for GhostESP firmware."""

    def __init__(self) -> None:
        super().__init__()
        # Where each listed AP sits in the device's AP list (its own [n]), by upper-cased BSSID.
        # A station is acted on through its AP, so its record needs this.
        self._ap_positions: dict[str, int] = {}
        # Which run of the board's list its numbers are of now, and the address each number was
        # given with in that run. The sender's thread starts a run and the reader's thread reads it.
        self._run = 1
        self._numbered: dict[int, Mac] = {}
        self._list_lock = threading.Lock()
        # The record the board has begun to print, taken only line by whole line in its order.
        self._record: _Record | None = None
        # Commands the app is writing or wrote, until their echo is read. The sender's thread adds
        # to the list and the reader's thread takes from it.
        self._notes: list[str] = []
        # How many notes from the oldest on the board is past: it reads one command after the
        # other, so an echo says it is past every command written before it too.
        self._past = 0
        # The commands that start the board's list again whose write failed before their echo. A
        # write can fail after its bytes went, and the echo is then the only sign. None is let go:
        # one command can fail twice, and how many of them the board will still read is not known.
        self._taken_back: set[str] = set()
        self._notes_lock = threading.Lock()
        # Bytes of a print of names from the air that may still come; below 0 when none can.
        # Only the bytes that pass make it smaller.
        self._names_left = -1
        self._flipper_record: dict | None = None
        self._airtag_record: dict | None = None

    def note_command(self, command: str) -> None:
        """The app is about to write *command*. Its echo is then told from the board's answer.
        This is called before the write: the echo can be read before the write returns.

        The echo is a whole line that is the command, behind the prompt or not: the board prints
        its prompt once until the next command, so a command written after a scan's first line
        comes back bare. An echo means a line of this text was written and a line of this text
        was read. It does not say that the board printed it: a name it prints can make the same
        whole line first, take the note, and the board's own echo is then read as any line."""
        words = " ".join(command.split())
        with self._notes_lock:
            if len(self._notes) == _NOTES_KEPT:
                if self._past:
                    self._past -= 1
                elif self.restarts_list(self._notes[0]) and not any(
                        map(self.restarts_list, self._notes[1:])):
                    # The only sign that the board's list starts again is not let go before its
                    # echo, or old rows would take their numbers back. The next oldest goes. The
                    # new command does not stand in for it: its note can still be taken back.
                    self._notes[0], self._notes[1] = self._notes[1], self._notes[0]
            self._notes = (self._notes + [words])[-_NOTES_KEPT:]

    def forget_command(self, command: str) -> None:
        """Take back a note of *command*: it was not written after all. Its echo may have been
        read already, which took the note."""
        words = " ".join(command.split())
        with self._notes_lock:
            if words in self._notes:
                self._take_note(words)
                if self.restarts_list(words):
                    self._taken_back.add(words)

    def _echoed(self, command: str) -> bool:
        """True, and the note taken, when *command* is one the app wrote and has not seen echoed.
        The run rises when the board is now past a command that starts its list again."""
        words = " ".join(command.split())
        with self._notes_lock:
            if words not in self._notes:
                return False
            before, at = self._past, self._take_note(words)
            read = [words, *self._notes[before:at]]
            self._past = max(self._past, at)
        if any(map(self.restarts_list, read)):
            with self._list_lock:
                self._start_run()
        return True

    def _went_after_all(self, command: str) -> bool:
        """True, and a run started, when *command* is one whose write failed."""
        with self._notes_lock:
            if " ".join(command.split()) not in self._taken_back:
                return False
        with self._list_lock:
            self._start_run()
        return True

    def _take_note(self, words: str) -> int:
        """Take the oldest note of *words* the board is not past, or one it is past when there
        is no other, and give the place it had. The caller holds the notes' lock."""
        unread = self._notes[self._past:]
        at = self._past + unread.index(words) if words in unread else self._notes.index(words)
        self._notes.pop(at)
        if at < self._past:
            self._past -= 1
        return at

    def _restart_unread(self) -> bool:
        """Whether a command that starts the board's list again was written and not echoed yet."""
        with self._notes_lock:
            return any(map(self.restarts_list, self._notes[self._past:]))

    def restarts_list(self, command: str) -> bool:
        """Whether *command*, written to the board, empties or replaces its access point list. The
        ingestor asks before the write and takes the old numbers off the port's targets."""
        words = command.split(maxsplit=1)
        return bool(words) and words[0].lower() in _EMPTIES_THE_LIST

    def reset_scan_index(self) -> None:
        """Forget where each AP sits in the device's list: the list was cleared (`clearlist -a`) or
        the device rebooted. What it lists next is a new run. Wired from the command sink; a
        UI-only Clear that never reaches the device must NOT call this."""
        with self._list_lock:
            self._start_run()

    def _start_run(self) -> None:
        """Count one more run of the board's list, in which no number is known yet. The caller
        holds the list's lock."""
        self._run += 1
        self._numbered.clear()
        self._ap_positions.clear()

    def _run_of(self, held: dict, address: Mac) -> int | None:
        """The run the open row's number is of. None when the number may be of a list that is no
        longer the board's: the list started again since the row was first given, or a command
        that starts it is written and its echo not read, so which side of it the row is on is
        not known."""
        with self._list_lock:
            if self._restart_unread():
                return None
            # The row is given again with each later field, and is of the run it began in.
            if "run" not in held:
                held["run"] = self._note_ap_position(address, held["index"])
            return held["run"] if held["run"] == self._run else None

    def _note_ap_position(self, address: Mac, number: int) -> int:
        """Note that the board lists *address* at *number*, and give the run that is in. A number
        that comes with a second address is of a new list, whether or not its start was seen.
        The caller holds the list's lock."""
        if self._numbered.get(number, address) != address:
            self._start_run()
        self._numbered[number] = address
        self._ap_positions.pop(address, None)
        self._ap_positions[address] = number
        for kept in (self._ap_positions, self._numbered):
            if len(kept) > _MAX_AP_POSITIONS:
                del kept[next(iter(kept))]
        return self._run

    @property
    def protocol_name(self) -> str:
        return "ghost-esp"

    capabilities = frozenset({"ble", "deauth", "gps", "wifi"})

    def _take(self, line: str) -> bool:
        """Take *line* into the open record when it is the record's next field. Any other line
        ends the record, and what the record held is not given."""
        record = self._record
        for at, field in enumerate(record.fields):
            match = field.line.fullmatch(line)
            if match:
                record.data[field.key] = field.read(match.group(1))
                record.fields = record.fields[at + 1:]
                return True
            if field.needed:
                break
        self._record = None
        return False

    def _give(self, line: str) -> Event | ParsedEvent | None:
        """The open record's row, once no needed field is still to come."""
        record = self._record
        if any(field.needed for field in record.fields):
            return None
        return record.build(record.data, line)

    def _network(self, held: dict, _line: str) -> ApSeen | None:
        address, number = Mac.of(held["bssid"]), number_of(held["index"])
        run = self._run_of(held, address)
        if run is None or number is None:
            run = number = None
        return ApSeen.of(_SOURCE, address=address, **_kept(held["ssid"]),
                         channel=channel_of(held["channel"]), rssi=rssi_of(held["rssi"]),
                         auth=_whole(held.get("encryption", ""), _SECURITY_KEPT),
                         band=_whole(held.get("band", ""), _BAND_KEPT),
                         run=run, number=number)

    def _station(self, held: dict, line: str) -> ParsedEvent:
        data = dict(held)
        # "Deauth Client" runs `select -a {index}`, so a client carries its access point's place
        # in the list. An access point this scan has not listed leaves it unset and the action is
        # not offered, instead of selecting whatever sits at a guess. So does a command that starts
        # the list again until its echo is read; if it was not written, the places still hold.
        place = self._ap_positions.get(data["ap_mac"].upper())
        if place is not None and not self._restart_unread():
            data["index"] = place
        return ParsedEvent(event_type="client_found", data=data, raw=line)

    @staticmethod
    def _handshake(held: dict, line: str) -> ParsedEvent:
        return ParsedEvent(event_type="handshake_captured",
                           data={**held, "bssid": held["ap_mac"]}, raw=line)

    def parse_line(self, line: str) -> Event | ParsedEvent | None:
        line = line.strip()
        if not line:
            return None
        prompt = _RE_PROMPT.match(line)
        rest = line[prompt.end():].strip() if prompt else line
        names = _RE_NAMES_PRINT.fullmatch(rest)
        if names:
            count = int(names.group(1))
            # The line end is counted as one byte and a stripped space as none: what has passed
            # is never counted as more than it was. A name can write this line too, so one read
            # while a count runs may lengthen the count and never shortens it.
            asked = count * _NAME_MOST + (count - 1) * 2 - len(names.group(2)) - 1
            self._names_left = max(self._names_left, asked)
            self._record = None
            return NamesFromTheAir.of(_SOURCE, text=line)
        if self._names_left >= 0:
            self._names_left -= len(rest) + 1
            return NamesFromTheAir.of(_SOURCE, text=line)
        if self._echoed(rest):
            self._record = None
            return CommandEchoed.of(_SOURCE, command=rest)
        if self._went_after_all(rest):
            self._record = None
            return ListRestarted.of(_SOURCE, command=rest)
        line = rest
        if self._record is not None and self._take(line):
            return self._give(line)

        m = _RE_AP.fullmatch(line)
        if m:
            return ApSeen.of(_SOURCE, address=Mac.of(m.group(2)), **_kept(m.group(1).strip()),
                             channel=channel_of(int(m.group(3))), rssi=rssi_of(int(m.group(4))),
                             auth="", band="", run=None, number=None)

        # Before the older forms below are searched for: they would find their text in the name.
        m = _RE_BLE.fullmatch(line)
        if m:
            return _device(m.group(1), m.group(2).strip(), int(m.group(3)))

        m = _RE_AP_START.fullmatch(line)
        if m:
            self._record = _Record(self._network, {"ssid": m.group(2), "index": int(m.group(1))},
                                   _AP_FIELDS)
            return None
        m = _RE_LISTED_STATION.fullmatch(line)
        if m:
            # The station list has its own numbering. It is not a `select -a` position.
            self._record = _Record(self._station,
                                   {"client_mac": m.group(2), "station_index": int(m.group(1))},
                                   _LISTED_STATION_FIELDS)
            return None
        if line == _NEW_STATION:
            self._record = _Record(self._station, {}, _NEW_STATION_FIELDS)
            return None
        if line == _HANDSHAKE_START:
            self._record = _Record(self._handshake, {}, _HANDSHAKE_FIELDS)
            return None

        # The header identifies the tracker. Continuation lines belong to whichever record is
        # open.
        m = _RE_FLIPPER_START.match(line)
        if m:
            self._flipper_record = {"seen_as": "flipper"}
            return None
        m = _RE_AIRTAG_START.match(line)
        if m:
            self._airtag_record = {"seen_as": "airtag"}
            return None
        active = self._flipper_record if self._flipper_record is not None else self._airtag_record
        if active is not None:
            m = _RE_TRK_MAC.match(line)
            if m:
                active["address"] = m.group(1)
                return None
            m = _RE_TRK_NAME.match(line)
            if m:
                active["name"] = m.group(1).strip().rstrip(",").strip()
                return None
            m = _RE_TRK_RSSI.match(line)
            if m:
                if self._flipper_record is active:  # clear whichever record just closed
                    self._flipper_record = None
                else:
                    self._airtag_record = None
                if "address" not in active:  # A record without a MAC cannot identify a device.
                    return None
                return _device(active["address"], active.get("name"), int(m.group(1)),
                               active["seen_as"])

        if _RE_NAME_ROW.fullmatch(line):
            return TextLine.of(_SOURCE, text=line, kind=LineKind.INFO)

        # Probe request
        m = _RE_PROBE.search(line)
        if m:
            return ParsedEvent(
                event_type="probe_request",
                data={"mac": m.group(1), "ssid": m.group(2)},
                raw=line,
            )

        # Deauth detected
        m = _RE_DEAUTH.search(line)
        if m:
            return DeauthHeard.of(_SOURCE, address=Mac.of(m.group(1)))

        # Beacon flood
        if _RE_BEACON_SPAM.search(line):
            return BeaconFlood.of(_SOURCE)

        # Evil portal
        m = _RE_EVIL_PORTAL.search(line)
        if m:
            return PortalSaid.of(_SOURCE, action=m.group(1).lower())

        # Credential capture
        m = _RE_CAPTURE.search(line)
        if m:
            return ParsedEvent(
                event_type="capture",
                data={"type": m.group(1), "value": m.group(2).strip()},
                raw=line,
            )

        # GPS data
        m = _RE_GPS.search(line)
        if m:
            return PositionFix.of(_SOURCE, lat=float(m.group(1)), lon=float(m.group(2)))

        # SD card
        m = _RE_SD.search(line)
        if m:
            return CardSaid.of(_SOURCE, text=m.group(1).strip())

        # Error
        m = _RE_ERROR.search(line)
        if m:
            return TextLine.of(_SOURCE, text=m.group(1).strip(), kind=LineKind.ERROR)

        # Generic status
        m = _RE_STATUS.search(line)
        if m:
            return TextLine.of(_SOURCE, text=m.group(1).strip(), kind=LineKind.STATUS)

        return TextLine.of(_SOURCE, text=line, kind=LineKind.INFO)

    def get_commands(self) -> list[CommandInfo]:
        """GhostESP command set.

        Verbs are the ones documented at docs.ghostesp.net / the Spooks4576 wiki. Offensive-TX verbs
        (deauth/EAPOL-logoff/SAE flood/beacon spam/probe flood/KARMA/BLE spam/AirTag spoof/DHCP starve)
        carry an explicit danger= so safety.classify() is authoritative rather than relying on the
        keyword-scan fallback. Scans/lists/captures/settings are receive-only or config -> safe.
        """
        return [
            # WiFi scanning / association
            CommandInfo("scanap", "WiFi", "Scan for access points"),
            CommandInfo("scansta", "WiFi", "Scan for stations"),
            CommandInfo("scanall", "WiFi", "Combined AP + station scan"),
            CommandInfo("stopscan", "WiFi", "Stop current scan"),
            CommandInfo("list -a", "WiFi", "List scanned APs"),
            CommandInfo("list -s", "WiFi", "List scanned stations"),
            CommandInfo("connect <ssid> [pass]", "WiFi", "Join an infrastructure network (enables on-LAN recon)", "ssid,pass",
                        changes="join"),
            CommandInfo("disconnect", "WiFi", "Leave the current network"),
            CommandInfo("listenprobes", "WiFi", "Passively monitor probe requests"),
            CommandInfo("listenprobes stop", "WiFi", "Stop the probe-request monitor"),
            CommandInfo("pineap", "WiFi", "Monitor for Wi-Fi Pineapple / rogue-AP beacons"),
            CommandInfo("pineap -s", "WiFi", "Stop the Pineapple monitor"),
            # Local network reads require a connection.
            CommandInfo("scanports", "WiFi", "Port-scan the joined LAN"),
            CommandInfo("scanarp", "WiFi", "ARP-sweep the joined LAN"),
            CommandInfo("scanlocal", "WiFi", "mDNS / host discovery on the joined LAN"),
            CommandInfo("scanssh", "WiFi", "Discover SSH hosts on the joined LAN"),
            CommandInfo("netbiosscan", "WiFi", "NetBIOS name scan on the joined LAN"),
            CommandInfo("httpbannerscan", "WiFi", "Grab HTTP banners on the joined LAN"),
            CommandInfo("snmpprobe", "WiFi", "Probe for SNMP hosts on the joined LAN"),
            CommandInfo("enumscan", "WiFi", "Enumerate services/hosts on the joined LAN"),
            CommandInfo("congestion", "WiFi", "Channel-congestion analyzer"),
            # More WiFi recon/status (commandline.c @ Development-deki, all SAFE reads).
            CommandInfo("sweep", "WiFi", "Combined AP + station + BLE sweep, saved to SD"),
            CommandInfo("wpa3check", "WiFi", "Check WPA3/PMF compliance of the selected AP"),
            CommandInfo("trackap", "WiFi", "Track the selected AP by RSSI (needs select -a)"),
            CommandInfo("tracksta", "WiFi", "Track the selected station by RSSI (needs select -s)"),
            CommandInfo("wifistatus", "WiFi", "Show Wi-Fi STA status (SSID/RSSI/BSSID/channel)"),
            CommandInfo("autoreconnect <on|off>", "WiFi", "Toggle Wi-Fi auto-reconnect", "on|off"),
            # Toggling a physical plug requires an explicit warning.
            CommandInfo("tplinktest <on|off|loop>", "WiFi", "Toggle a TP-Link Kasa smart plug",
                        "on|off|loop", danger="lab-only"),
            # On-device Flock detection is passive and independent of the OSM map import.
            CommandInfo("flockscan", "Flock", "Scan for Flock Safety ALPR cameras"),
            CommandInfo("flocklist", "Flock", "List detected Flock ALPR cameras"),
            CommandInfo("flockstop", "Flock", "Stop the Flock ALPR scan"),
            # Starting or reloading the filter can intercept client DNS traffic. Both require
            # the lab warning. Blocklist queries and edits do not intercept traffic.
            CommandInfo("sinkhole start", "Sinkhole", "Start the DNS sinkhole on :53",
                        danger="lab-only"),
            CommandInfo("sinkhole reload", "Sinkhole", "Reload the sinkhole blocklist (live)",
                        danger="lab-only"),
            CommandInfo("sinkhole stop", "Sinkhole", "Stop the DNS sinkhole"),
            CommandInfo("sinkhole status", "Sinkhole", "Sinkhole running state + config"),
            CommandInfo("sinkhole stats", "Sinkhole", "Sinkhole query/block counters"),
            CommandInfo("sinkhole add <domain>", "Sinkhole", "Add a blocklist domain", "domain"),
            CommandInfo("sinkhole remove <domain>", "Sinkhole", "Remove a blocklist domain",
                        "domain"),
            CommandInfo("sinkhole log <state>", "Sinkhole", "Toggle query logging", "on|off"),
            CommandInfo("sinkhole download", "Sinkhole", "Download the configured blocklist"),
            # WiFi attacks
            CommandInfo("attack -d", "Offensive", "Deauthentication attack (needs a prior select -a)", danger="lab-only"),
            CommandInfo("attack -e", "Offensive", "EAPOL logoff (works where 802.11w PMF blocks classic deauth)", danger="lab-only"),
            CommandInfo("attack -s <password>", "Offensive", "SAE flood vs WPA3 (needs ESP32-C5/C6 + target PSK)", "password", danger="lab-only"),
            CommandInfo("attack -c", "Offensive", "Channel Switch Announcement (CSA) — forces clients off the AP's channel", danger="lab-only"),
            CommandInfo("attack -g <ssid> <password>", "Offensive", "GTK abuse attack on the selected AP", "ssid password", danger="lab-only"),
            CommandInfo("attack -hsd", "Offensive", "Handshake capture + deauth (needs a prior select -a)", danger="lab-only"),
            CommandInfo("saeflood <password>", "Offensive", "SAE association flood vs WPA3", "password", danger="lab-only"),
            CommandInfo("stopsaeflood", "Offensive", "Stop the SAE flood"),
            CommandInfo("beaconspam -r", "Offensive", "Beacon spam (random SSIDs)", danger="lab-only"),
            CommandInfo("beaconspam -rr", "Offensive", "Rickroll beacon spam", danger="lab-only"),
            CommandInfo("beaconspam -l", "Offensive", "Beacon spam cloning all visible SSIDs", danger="lab-only"),
            CommandInfo("beaconspam <name>", "Offensive", "Beacon spam a specific SSID", "name", danger="lab-only"),
            # Beacon list controls configure spam and retain the same warning.
            CommandInfo("beaconadd <ssid>", "Offensive", "Add an SSID to the beacon-spam list",
                        "ssid", danger="lab-only"),
            CommandInfo("beaconremove <ssid>", "Offensive", "Remove an SSID from the spam list",
                        "ssid", danger="lab-only"),
            CommandInfo("beaconclear", "Offensive", "Clear the spam list", danger="lab-only"),
            CommandInfo("beaconshow", "Offensive", "Show the beacon-spam list", danger="lab-only"),
            CommandInfo("beaconspamlist", "Offensive", "Beacon-spam every SSID on the list",
                        danger="lab-only"),
            # Stopping a transmission must remain available. The stop path in cmd_wifi.c cannot
            # transmit.
            CommandInfo("stopspam", "Offensive", "Stop the beacon-spam attack"),
            CommandInfo("stopdeauth", "Offensive", "Stop the deauth attack"),
            CommandInfo("karma start", "Offensive", "KARMA evil-twin: answer probes with the SSIDs clients ask for", danger="lab-only"),
            CommandInfo("karma stop", "Offensive", "Stop KARMA"),
            CommandInfo("dhcpstarve start", "Offensive", "DHCP-starvation flood (exhaust a LAN's address pool)", danger="lab-only"),
            CommandInfo("dhcpstarve stop", "Offensive", "Stop DHCP starvation"),
            CommandInfo("dhcpstarve display", "Offensive", "Show DHCP-starvation status",
                        danger="lab-only"),
            CommandInfo("stop", "Offensive", "Stop current attack"),
            # Evil portal
            CommandInfo("startportal", "Offensive", "Start evil portal", danger="lab-only"),
            CommandInfo("stopportal", "Offensive", "Stop evil portal"),
            CommandInfo("listportals", "Offensive", "Installed portal bundles", danger="lab-only"),
            CommandInfo("evilportal -c <cmd>", "Offensive", "Portal HTML: sethtmlstr / clear",
                        "cmd", danger="lab-only"),
            CommandInfo("webauth on", "Offensive", "Enable web-UI auth", danger="lab-only"),
            CommandInfo("webauth off", "Offensive", "Disable web-UI auth", danger="lab-only"),
            # These commands inject keyboard or mouse input into the host. Their names do not
            # trigger a warning, so mark them explicitly.
            CommandInfo("badusb run <file>", "Offensive", "Run a DuckyScript (HID injection)",
                        "file", danger="lab-only"),
            CommandInfo("badusb exec <size>", "Offensive", "Receive a DuckyScript then inject it",
                        "size", danger="lab-only"),
            CommandInfo("badusb type <text>", "Offensive", "Type text via the USB keyboard",
                        "text", danger="lab-only"),
            CommandInfo("badusb keysend <mod> <key>", "Offensive", "Send one HID keypress",
                        "mod key", danger="lab-only"),
            CommandInfo("badusb jiggle_start", "Offensive", "Start the USB mouse jiggler",
                        danger="lab-only"),
            CommandInfo("badusb keyboard_start", "Offensive", "Enter USB keyboard (HID) mode",
                        danger="lab-only"),
            CommandInfo("badusb trackpad_start", "Offensive", "Enter USB trackpad (HID) mode",
                        danger="lab-only"),
            # BLE
            CommandInfo("blescan", "BLE", "Scan for BLE devices"),
            CommandInfo("blescan -s", "BLE", "Stop BLE operations"),
            CommandInfo("blescan -f", "BLE", "Scan for Flipper Zero devices"),
            CommandInfo("blescan -ds", "BLE", "Detect BLE-spam sources"),
            CommandInfo("blescan -r", "BLE", "Raw BLE traffic scan"),
            CommandInfo("trackgatt", "BLE", "Track a BLE (GATT) device by RSSI"),
            # The firmware exposes skimmer detection only as a capture mode.
            CommandInfo("blewardriving", "BLE", "BLE wardriving (GPS-tagged beacons)"),
            CommandInfo("blewardriving -s", "BLE", "Stop BLE wardriving"),
            # blespam takes a mode (cmd_ble.c L277-311); bare blespam only prints usage.
            CommandInfo("blespam -random", "Offensive", "BLE pairing-popup spam (random)", danger="lab-only"),
            CommandInfo("blespam -apple", "Offensive", "BLE pairing-popup spam (Apple)", danger="lab-only"),
            CommandInfo("blespam -samsung", "Offensive", "BLE pairing-popup spam (Samsung)", danger="lab-only"),
            CommandInfo("blespam -google", "Offensive", "BLE pairing-popup spam (Google)", danger="lab-only"),
            CommandInfo("blespam -ms", "Offensive", "BLE pairing-popup spam (Microsoft Swift Pair)", danger="lab-only"),
            CommandInfo("blespam -s", "Offensive", "Stop BLE spam"),
            CommandInfo("aerialscan", "BLE", "Scan for AirTags / aerial trackers"),
            # Detection is passive. Spoofing transmits.
            CommandInfo("aeriallist", "BLE", "List detected aerial trackers"),
            CommandInfo("aerialtrack <target>", "BLE", "Track an aerial target by RSSI", "target"),
            CommandInfo("aerialstop", "BLE", "Stop the aerial track"),
            CommandInfo("aerialspoofstop", "BLE", "Stop the aerial spoof"),
            # Forged frames require an explicit transmission warning.
            CommandInfo("aerialspoof <id> <lat> <lon> <alt>", "Offensive", "Spoof an aerial/RID ID (TX)",
                        "id lat lon alt", danger="lab-only"),
            CommandInfo("listairtags", "BLE", "List detected AirTags"),
            CommandInfo("selectairtag <idx>", "BLE", "Select an AirTag by index", "idx"),
            CommandInfo("spoofairtag", "Offensive", "Spoof an AirTag advertisement",
                        danger="lab-only"),
            CommandInfo("stopspoof", "Offensive", "Stop the AirTag spoof"),
            CommandInfo("listflippers", "BLE", "List nearby Flipper Zero devices"),
            CommandInfo("selectflipper <idx>", "BLE", "Select a Flipper by index", "idx"),
            # These reads are unavailable on ESP32-S2.
            CommandInfo("listgatt", "BLE", "List discovered BLE GATT devices"),
            CommandInfo("selectgatt <idx>", "BLE", "Select a GATT device by index", "idx"),
            CommandInfo("enumgatt", "BLE", "Enumerate GATT services on the selected device"),
            CommandInfo("listadv", "BLE", "List detected BLE advertisers"),
            # Packet capture (receive-only)
            CommandInfo("capture -eapol", "Capture", "Capture EAPOL / handshakes"),
            CommandInfo("capture -probe", "Capture", "Capture probe requests"),
            CommandInfo("capture -deauth", "Capture", "Capture deauth frames"),
            CommandInfo("capture -beacon", "Capture", "Capture beacon frames"),
            CommandInfo("capture -raw", "Capture", "Capture raw 802.11 traffic"),
            CommandInfo("capture -wps", "Capture", "Capture WPS traffic"),
            CommandInfo("capture -pwn", "Capture", "Capture Pwnagotchi frames"),
            CommandInfo("capture -ble", "Capture", "Capture BLE traffic to PCAP"),
            CommandInfo("capture -wiresharkble", "Capture", "Stream BLE to Wireshark"),
            CommandInfo("capture -skimmer", "Capture", "Detect BLE card skimmers (to PCAP)"),
            CommandInfo("capture -stop", "Capture", "Stop packet capture"),
            # Wardrive
            CommandInfo("startwd", "Wardrive", "Start wardriving"),
            CommandInfo("startwd -s", "Wardrive", "Stop wardriving"),
            # WiGLE upload integration (commandline.c @ Development-deki, all SAFE).
            CommandInfo("wigle API <name>:<token>", "Wardrive",
                        "Set WiGLE creds — APIName:APIToken (the API subcommand is case-sensitive)", "name:token"),
            CommandInfo("wigle auto <on|off>", "Wardrive", "Toggle auto-upload at boot", "on|off"),
            CommandInfo("wigle donate <on|off>", "Wardrive", "Toggle donating to WiGLE", "on|off"),
            CommandInfo("wigle show", "Wardrive", "Show current WiGLE settings"),
            CommandInfo("wigle list", "Wardrive", "List stored uploaded-CSV memory"),
            CommandInfo("wigle files <page>", "Wardrive", "List GPS CSVs to upload", "page"),
            CommandInfo("wigle upload all", "Wardrive", "Upload all pending wardrive CSVs"),
            CommandInfo("wigle upload <file>", "Wardrive", "Upload one wardrive CSV", "file"),
            CommandInfo("wigle stats", "Wardrive", "Show WiGLE account stats"),
            # Streaming wardrive (passive AP/BLE+GPS records; commandline.c, SAFE).
            CommandInfo("wdstream start", "Wardrive", "Start the streaming wardrive"),
            CommandInfo("wdstream stop", "Wardrive", "Stop the streaming wardrive"),
            CommandInfo("wdstream status", "Wardrive", "Streaming-wardrive status"),
            # These add-on analyzers only receive. Even the Sub-GHz replay display has no CLI
            # transmit path.
            CommandInfo("nrf24 start", "NRF24", "Start the nRF24 2.4GHz analyzer (RX-only)"),
            CommandInfo("nrf24 stop", "NRF24", "Stop the nRF24 analyzer"),
            CommandInfo("nrf24 status", "NRF24", "nRF24 analyzer state + SPI pins"),
            CommandInfo("subghz start", "SubGHz", "Start the CC1101 sub-GHz scanner (RX-only)"),
            CommandInfo("subghz stop", "SubGHz", "Stop the SubGHz scanner"),
            CommandInfo("subghz status", "SubGHz", "SubGHz scanner state + snapshot + pins"),
            CommandInfo("subghz capture", "SubGHz", "Capture a spectrum snapshot in RAM", "name"),
            CommandInfo("subghz save", "SubGHz", "Save the current snapshot to SD", "name"),
            CommandInfo("subghz load <name>", "SubGHz", "Load a saved snapshot", "name"),
            CommandInfo("subghz list", "SubGHz", "List saved SubGHz snapshots on SD"),
            # Cast
            CommandInfo("dialconnect", "Cast", "DIAL / Chromecast control of LAN smart TVs"),
            # Print
            CommandInfo("powerprinter <ip> <text> <font> <align>", "Print", "Send a job to a LAN printer", "ip,text,font,align"),
            # Comm bridge (ESP-to-ESP over UART)
            CommandInfo("commdiscovery", "Comm", "Discover a peer ESP over the comm bridge"),
            CommandInfo("commconnect", "Comm", "Connect to a discovered peer ESP"),
            CommandInfo("commsend <cmd>", "Comm", "Relay a command to the peer ESP", "cmd"),
            CommandInfo("commstatus", "Comm", "Comm bridge status"),
            CommandInfo("commdisconnect", "Comm", "Disconnect the comm bridge"),
            CommandInfo("commsetpins <rx> <tx>", "Comm", "Set the comm-bridge UART pins", "rx,tx"),
            # System
            CommandInfo("badusb list", "System", "List BadUSB scripts on the SD card"),
            CommandInfo("badusb stop", "System", "Stop the current BadUSB script"),
            CommandInfo("chipinfo", "System", "Device / chip info"),
            CommandInfo("reboot", "System", "Reboot device", changes="restart"),
            CommandInfo("gpsinfo", "System", "GPS status"),
            CommandInfo("sd info", "System", "SD card info"),
            CommandInfo("rgbmode", "System", "Set the RGB LED mode"),
            CommandInfo("settings", "System", "Show settings"),
            CommandInfo("settings list", "System", "List all settings"),
            CommandInfo("settings get <key>", "System", "Read a setting value", "key"),
            CommandInfo("settings set <key> <value>", "System", "Write a setting value", "key,value"),
            CommandInfo("settings reset", "System", "Reset settings to defaults", changes="reset"),
            CommandInfo("mem", "System", "Heap diagnostics"),
            CommandInfo("mem dump", "System", "Dump heap diagnostics"),
            CommandInfo("timezone <TZ>", "System", "Set the device timezone", "TZ"),
            # Config / apps / SoftAP management (commandline.c @ Development-deki, all SAFE).
            CommandInfo("gpspin <pin>", "System", "Set the GPS UART RX pin (no arg = show)", "pin"),
            CommandInfo("gpsbaud <rate>", "System", "Set the GPS UART baud rate", "rate"),
            CommandInfo("loadconfig", "System", "Load config.cfg from SD and apply"),
            CommandInfo("apps list", "System", "List installed SD-card plugin apps"),
            CommandInfo("apps reload", "System", "Rescan the SD card + reload app manifests"),
            CommandInfo("apps info <id>", "System", "Show details for an installed app", "id"),
            CommandInfo("apps run <id>", "System", "Launch an installed app by id", "id"),
            CommandInfo("apps stop", "System", "Stop the currently running app"),
            CommandInfo("apps reset <id>", "System", "Reset an app's saved state", "id"),
            CommandInfo("apenable on", "System", "Enable the device SoftAP on boot"),
            CommandInfo("apenable off", "System", "Disable the device SoftAP on boot"),
            CommandInfo("apcred <ssid> <pwd>", "System", "Set SoftAP SSID/password", "ssid pwd"),
            CommandInfo("webuiap on", "System", "Restrict the Web UI to the AP interface"),
            CommandInfo("webuiap off", "System", "Allow the Web UI on all interfaces"),
            CommandInfo("webuiap status", "System", "Show whether the Web UI is AP-only"),
            # All IR transmitters require explicit lab warnings.
            CommandInfo("ir send <path> <button>", "IR", "Transmit a saved/captured IR signal (replay)", "path button", danger="lab-only"),
            CommandInfo("ir inline", "IR", "Enter inline IR-send mode", danger="lab-only"),
            CommandInfo("ir universals send <index>", "IR", "Send a universal-remote IR code by index", "index", danger="lab-only"),
            CommandInfo("ir universals sendall <file> <button> <delay>", "IR", "Send all universal codes for a button", "file button delay", danger="lab-only"),
            # ir dazzler is a continuous IR STROBE (optical light, outside 47 U.S.C. §333's radio scope; epilepsy warning).
            CommandInfo("ir dazzler", "IR", "Continuous IR strobe/dazzler (optical, epilepsy warning)", danger="lab-only"),
            CommandInfo("ir dazzler stop", "IR", "Stop the IR dazzler"),
            CommandInfo("nfc emulate uid <uid>", "NFC", "Emulate an NFC tag by UID", "uid", danger="lab-only"),
            CommandInfo("nfc emulate ndef url <url>", "NFC", "Emulate an NDEF URL tag", "url", danger="lab-only"),
            CommandInfo("nfc emulate file <path>", "NFC", "Emulate a saved NFC tag file", "path", danger="lab-only"),
            CommandInfo("nfc hardnested known <blk> <ab> <key> target <tblk> <tab>", "NFC",
                        "MIFARE hardnested key-recovery attack", "blk ab key tblk tab", danger="lab-only"),
            CommandInfo("nfctest", "NFC", "NDEF-emulate self-test (TX)", danger="lab-only"),
            # Starting interception requires a transmission warning. The other operations are
            # read-only.
            CommandInfo("ethpoison start", "Offensive", "Ethernet ARP-poison MITM (harvests creds/cookies)", danger="lab-only"),
            CommandInfo("ethpoison stop", "Network", "Stop the Ethernet ARP-poison"),
            CommandInfo("ethpoison list", "Network", "List poisoned hosts"),
            CommandInfo("ethpoison cookies", "Network", "Show harvested cookies"),
            CommandInfo("ethpoison creds", "Network", "Show harvested credentials"),
            CommandInfo("ethpoison status", "Network", "Ethernet ARP-poison status"),
            # The external tag emulator transmits and needs an explicit warning.
            CommandInfo("chameleon emulator", "NFC", "Drive a Chameleon Ultra to emulate a tag (TX)", danger="lab-only"),
            CommandInfo("chameleon connect", "NFC", "Connect to a Chameleon Ultra"),
            CommandInfo("chameleon scanhf", "NFC", "Chameleon HF (13.56 MHz) scan"),
            CommandInfo("chameleon scanlf", "NFC", "Chameleon LF (125 kHz) scan"),
            CommandInfo("help", "System", "Show help"),
            # Channel controls have no standalone command. The Flipper bridge supports Bluetooth
            # only.
            CommandInfo("blebridge", "Flipper", "Bridge to a selected Flipper over BLE"),
        ]

    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        if args:
            arg_str = " ".join(str(v) for v in args.values())
            return f"{cmd} {arg_str}"
        return cmd

    def identify(self, line: str) -> bool:
        """True for a line that begins with GhostESP's own words, such as its answer to `help`,
        "Ghost ESP Command Categories:" (cmd_help.c:893). A name in a row claims nothing."""
        return line.strip().startswith(("GhostESP", "[Ghost]", "Ghost ESP"))


TARGET_ACTIONS: dict[TargetType, list[TargetAction]] = {
    TargetType.AP: [
        TargetAction("Deauth AP", "attack -d", "Disconnect all clients from this AP", ActionCategory.ATTACK, requires_selection=True, pre_commands=["select -a {index}"]),
        TargetAction("Beacon Spam", "beaconspam -r", "Broadcast beacon flood near this AP", ActionCategory.ATTACK),
        TargetAction("Evil Portal", "startportal", "Start evil portal captive page", ActionCategory.ATTACK, chain_events=["portal_cred"]),
        TargetAction("Capture Traffic", "capture -eapol", "Start packet capture on this channel", ActionCategory.CAPTURE),
    ],
    TargetType.CLIENT: [
        TargetAction("Deauth Client", "attack -d", "Disconnect this client", ActionCategory.ATTACK, requires_selection=True, pre_commands=["select -a {index}"]),
    ],
    TargetType.BLE: [
        TargetAction("AirTag Scan", "aerialscan", "Scan for nearby AirTags", ActionCategory.SCAN),
        TargetAction("BLE Track", "trackgatt", "Track this device (RSSI)", ActionCategory.MONITOR),
    ],
}


from src.core.broadcast import BroadcastVerb  # noqa: E402  (bottom import avoids a cycle)

BROADCAST_CAPABILITIES = {
    BroadcastVerb.FIND_APS:           ((), "scanap"),
    BroadcastVerb.SCAN_STATIONS:      ((), "scansta"),
    BroadcastVerb.BLE_SCAN:           ((), "blescan"),
    BroadcastVerb.CAPTURE_HANDSHAKES: ((), "capture -eapol"),
    BroadcastVerb.DEAUTH_ALL:         (("select -a all",), "attack -d"),
    BroadcastVerb.BEACON_SPAM:        ((), "beaconspam -r"),
    # Keep BLE spam out of broadcast and target actions. STOP ALL must use stop. The narrower
    # stopscan leaves active transmissions running.
    BroadcastVerb.STOP_ALL:           ((), "stop"),
}
