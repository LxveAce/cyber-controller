"""BW16 protocol — serial parser for the RTL8720DN "Vampire Deauther" firmware.

The BW16 module (Realtek RTL8720DN, dual-band 2.4/5 GHz) running the Vampire
Deauther firmware exposes a real serial CLI built around ``AT+`` style
commands. This sets it apart from receive-only or display-only firmware: the
BW16 can both scan and transmit, so its offensive commands are annotated with
the appropriate danger class for the safety/disclaimer system.

Confirmed command set (Vampire Deauther):
    AT+SCAN              -- scan WiFi networks (2.4 + 5 GHz)
    AT+DEAUTHIDX=<n>     -- deauth the network at scan index n   (lab-only)
    AT+DEAUTHIDX=ALL     -- deauth all scanned networks          (lab-only)
    AT+BEACONRANDOM=<n>  -- beacon spam n random SSIDs           (lab-only)
    AT+STOP             -- stop the current operation

Command formatting (``format_command``) follows the AT+ convention: with no
args the command name is sent verbatim (``AT+SCAN``); with args the first value
is appended as ``=value`` (``AT+DEAUTHIDX=ALL``, ``AT+BEACONRANDOM=5``).

Parsing notes:
    The Vampire scan output was CONFIRMED on a real RTL8720DN at 115200 baud::

        [SCAN] Starting...
        [SCAN] Complete.
        [SCAN] Results:
        0: KashPatels007 (CH 1, RSSI -42)
        2: KashPatels007 (CH 44, RSSI -46)      # CH 36-165 == 5 GHz (dual-band)
        14:  (CH 136, RSSI -77)                 # empty SSID == hidden network

    Each result is ``<index>: <SSID> (CH <channel>, RSSI <rssi>)`` — the SSID may
    contain spaces or be empty, and channel/RSSI are always present (no BSSID is
    printed). ``parse_line`` matches that confirmed format first, with a tolerant
    bracketed layout (``[0] SSID ch:6 -42dBm BSSID``) kept as a fallback for other
    RTL deauther forks. Bracketed status tags map to events: ``[ERROR] ...`` ->
    ``status`` (ok=False), and ``[SCAN]`` / ``[SYS]`` / other tags -> ``info``
    (with the tag preserved). RTL8720 boot / Ameba SDK banner noise maps to
    ``info`` as well.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Annotated

from src.core.serial_handler import _CappedLine
from src.models.action import ActionCategory, TargetAction
from src.models.target import TargetType
from src.protocols.base import BaseProtocol, CommandInfo, ParsedEvent
from src.protocols.events import _LINE, Event, Length, LineKind, TextLine, record

# On RTL8720DN hardware the Vampire firmware prints channel and RSSI even for a hidden network.
# The SSID can be empty or contain spaces.
_RE_AP_VAMPIRE = re.compile(
    # Bound the SSID so a missing channel field cannot cause quadratic backtracking on the
    # reader thread. Empty names are valid.
    r"^(?P<index>\d+):\s(?P<ssid>.{0,64}?)\s*"
    r"\(CH\s+(?P<channel>\d+),\s*RSSI\s+(?P<rssi>-?\d+)\)\s*$",
    re.IGNORECASE,
)

# Fallback layout seen on some other RTL deauther forks (bracketed index,
# labelled fields, BSSID last): "[0] MySSID  ch:6  -42dBm  AA:BB:CC:DD:EE:FF".
# Channel, RSSI and BSSID are all optional so a sparse fork still parses. The shipped Vampire
# never prints this layout, and a network's name can print it, so its BSSID is only what the
# line said: the row is kept by its number, as a Vampire row is.
_RE_AP_BRACKET = re.compile(
    r"^\[(?P<index>\d+)\]\s+"
    r"(?P<ssid>.{1,64}?)"   # bounded: see _RE_AP_VAMPIRE (same O(n^2)-backtracking guard)
    r"(?:\s+ch:\s*(?P<channel>\d+))?"
    r"(?:\s+(?P<rssi>-?\d+)\s*dBm)?"
    r"(?:\s+(?P<bssid>[0-9A-Fa-f:]{17}))?"
    r"\s*$",
    re.IGNORECASE,
)

# Vampire status lines use bracketed tags such as [SCAN], [ERROR] and [SYS].
_RE_BRACKET_TAG = re.compile(r"^\[(?P<tag>[A-Za-z0-9_]+)\]\s*(?P<msg>.*)$")

# Bare AT acknowledgements seen on some forks: "OK" / "ERROR: reason".
_RE_STATUS = re.compile(r"^(OK|ERROR)\b\s*:?\s*(.*)$", re.IGNORECASE)

# The line the Vampire prints before the rows of a scan. A run of rows begins at it and ends at
# the board's next tag line.
_HEAD = "[SCAN] Results:"
#: The doubt of a row that came with no run open.
_OUTSIDE = {"reason": "outside", "numbers": [], "names": []}
#: The most names a run keeps, of its newest rows. A number given again after its name went is
#: still out of order, but not named twice.
_MOST_NAMES = 256
#: What a doubtful run says once the names of its older rows went.
_NAMES_WENT = {"reason": "names_went", "numbers": [_MOST_NAMES], "names": []}

_Text = Annotated[str, Length(0, _LINE)]


@record
class TaggedError(Event):
    """The board says something failed, behind its error tag."""

    OLD = "status"
    OLD_KEYS = {"ok": "ok", "tag": "tag", "message": "message"}
    ok: bool
    tag: _Text
    message: _Text | None


@record
class TaggedLine(Event):
    """A line behind any other tag."""

    OLD = "info"
    OLD_KEYS = {"tag": "tag", "message": "message"}
    tag: _Text
    message: _Text | None


@record
class Answered(Event):
    """A bare answer to a command: OK, or ERROR with what the board said of it."""

    OLD = "status"
    OLD_KEYS = {"ok": "ok", "message": "message"}
    ok: bool
    message: _Text | None


@dataclass
class _Run:
    """The rows the board printed after one head line, so far.

    The board numbers its own list and prints it in order, one row a line. A name it prints in
    a row is a network's, sent over the air: one with a line end in it splits its own row and
    can print a row of its own. So a run whose numbers do not rise, that gives a number twice,
    or that holds a line which is no row, is doubtful as a whole: a row in it may be a name's.
    Each reason is kept once, with the first numbers and names that gave it. The names of the
    newest :data:`_MOST_NAMES` rows are kept, and a doubtful run says when older ones went.
    """

    number: int
    doubts: list[dict] = field(default_factory=list)
    last: int | None = None  # the number of the row before
    names: dict[int, str] = field(default_factory=dict)  # the name each newest number was given
    went: bool = False  # whether names of older rows went

    def said(self) -> list[dict]:
        """The run's doubts as a row of it carries them, and that older names went."""
        return [*self.doubts, _NAMES_WENT] if self.went else list(self.doubts)

    def doubt(self, reason: str, numbers: tuple = (), names: tuple = ()) -> bool:
        """Mark the run doubtful for *reason*. False when it was already."""
        if any(doubt["reason"] == reason for doubt in self.doubts):
            return False
        self.doubts.append({"reason": reason, "numbers": list(numbers), "names": list(names)})
        return True

    def take(self, number: int, name: str) -> None:
        """Take the row *number*, named *name*, into the run."""
        if self.last is not None and number <= self.last:
            self.doubt("order", (self.last, number))
        if number in self.names:
            self.doubt("twice", (number,), (self.names[number], name))
        self.names[number] = name
        if len(self.names) > _MOST_NAMES:
            del self.names[next(iter(self.names))]
            self.went = True
        self.last = number


class BW16Protocol(BaseProtocol):
    """Parser and command formatter for the BW16 Vampire Deauther firmware.

    The BW16 (Realtek RTL8720DN, dual-band 2.4/5 GHz) speaks an ``AT+`` serial
    CLI. This protocol formats those commands, parses the numbered scan list
    plus the ``OK`` / ``ERROR`` acknowledgements, and treats Ameba-D / rltk_wlan
    SDK boot banners as informational noise.
    """

    @property
    def protocol_name(self) -> str:
        return "bw16"

    capabilities = frozenset({"deauth", "wifi"})

    def __init__(self) -> None:
        self._runs = 0  # the runs begun since this parser took the port
        self._run: _Run | None = None  # the run that is open, if one is
        # Whether the board's list started again since the last head. The board prints one head
        # for each scan, before any name, so only the first head after a restart is its own.
        self._head_expected = False
        # Whether a line that is no tag came while the head was expected: the board was still
        # printing the list before, and a name in it can print the head, so no head is known
        # for the board's own until the list starts again.
        self._still_listing = False
        self._before: tuple[_Run | None, bool, bool] = (None, False, False)  # before a note

    def note_command(self, command: str) -> None:
        """The app is about to write *command* to the board. One that starts its list again
        (:meth:`restarts_list`) restarts it here first: the board can print its new list before
        the write returns, and a head that a name prints after that is not the board's."""
        if self.restarts_list(command):
            self._before = (self._run, self._head_expected, self._still_listing)
            self.reset_scan_index()

    def forget_command(self, command: str) -> None:
        """*command* was not written after all: the list is as it was before it was noted."""
        if self.restarts_list(command):
            self._run, self._head_expected, self._still_listing = self._before

    def restarts_list(self, command: str) -> bool:
        """Whether *command*, written to the board, makes it list its scan again from the
        start: ``AT+SCAN``."""
        return command.strip().upper().startswith("AT+SCAN")

    def reset_scan_index(self) -> None:
        """The board's list starts again: the open run ends, and the next head is the board's
        own. Called before the app writes a command that restarts the list, and after a
        reboot."""
        self._run = None
        self._head_expected = True
        self._still_listing = False

    def parse_line(self, line: str) -> Event | ParsedEvent | None:
        """Parse a single BW16 serial output line.

        Returns an ``ap_found`` event for a recognised scan-list entry, an
        :class:`Answered` or :class:`TaggedError` for ``OK`` / ``ERROR``
        acknowledgements, a :class:`TaggedLine` for a line behind another tag, and a
        :class:`TextLine` for any other non-empty line (boot / SDK noise, unknown
        output). A whole blank line returns ``None``, and so does a line past 65,536 characters.
        That one ends a run or makes it doubtful, and opens none and is no entry of one. So does
        the end of a line the reader cut, which is otherwise plain text.

        A whole line ``[SCAN] Results:`` begins a run, and the next tag line or a restart of
        the list (:meth:`reset_scan_index`) ends it. A run whose head is not the first since a
        restart is doubtful from its start, with the reason ``outside``. Once a line that is no
        tag line came between a restart and its first head, every run until the next restart is
        doubtful from its start, with the reason ``still_listing``. Each
        ``ap_found`` carries ``run``: the count of the run it came in, or ``None`` outside one.
        A row of a doubtful run, or one outside any run, carries ``doubt``: the reasons, each
        ``{reason, numbers, names}`` (see :class:`_Run`). The line that first makes a run
        doubtful without being a row gives a ``scan_doubt`` event with ``run`` and ``doubt``.
        """
        whole = line
        cut = len(whole) > _LINE or isinstance(whole, _CappedLine)
        line = line.strip()
        if not line and not cut:
            return None

        run = self._run
        # Scan-list AP entry (confirmed Vampire format first, then fork fallback).
        for pattern in (_RE_AP_VAMPIRE, _RE_AP_BRACKET):
            m = pattern.match(line)
            # A cut one goes on as a line that is no row, and its scan is in doubt.
            if m and cut:
                break
            if m:
                event = self._ap_event(m, line)
                if run is None:
                    self._still_listing |= self._head_expected
                    event.data.update(run=None, doubt=[_OUTSIDE])
                    return event
                run.take(event.data["index"], event.data["ssid"])
                event.data["run"] = run.number
                if run.doubts:
                    event.data["doubt"] = run.said()
                return event

        # Bracketed status tags: [ERROR] -> failed status; [SCAN]/[SYS]/... -> info.
        m = None if m else _RE_BRACKET_TAG.match(line)
        if m:
            self._run = None
            # Before the head is looked for: a run that a cut line opened would hold rows with
            # no doubt on them.
            if cut:
                return self._too_long(whole)
            if line == _HEAD:
                self._runs += 1
                self._run = _Run(self._runs)
                # A second head, or one the app started no scan for, may be a name's.
                if self._still_listing:
                    self._run.doubt("still_listing")
                elif not self._head_expected:
                    self._run.doubt("outside")
                self._head_expected = False
            tag = m.group("tag").upper()
            msg = m.group("msg").strip() or None
            if tag == "ERROR":
                return TaggedError.of("bw16", ok=False, tag=tag, message=msg)
            return TaggedLine.of("bw16", tag=tag, message=msg)

        self._still_listing |= self._head_expected
        # A real row never splits: a line inside the list that is no row was cut from one.
        if run is not None and run.doubt("broken"):
            return ParsedEvent(event_type="scan_doubt",
                               data={"run": run.number, "doubt": run.said()}, raw=line)

        if cut:
            return self._too_long(whole)

        # Bare AT acknowledgement: OK / ERROR.
        m = _RE_STATUS.match(line)
        if m:
            return Answered.of("bw16", ok=m.group(1).upper() == "OK",
                               message=m.group(2).strip() or None)

        # Everything else (RTL8720 boot banner, Ameba SDK noise, unknowns).
        return TextLine.of("bw16", text=line, kind=LineKind.INFO)

    @staticmethod
    def _too_long(line: str) -> TextLine | None:
        """Take no answer of *line*, which the reader may have cut. The record refuses one past
        the bound, and that is logged. A shorter end of a cut line is plain text."""
        return TextLine.of("bw16", text=str(line), kind=LineKind.INFO)

    @staticmethod
    def _ap_event(m: re.Match[str], line: str) -> ParsedEvent:
        """Build an ``ap_found`` event from a matched scan-list line.

        Only the fields the firmware actually printed are populated; the index
        and SSID are always present, while channel / RSSI are optional. A BSSID a
        bracket row printed is ``said_bssid``, never the access point's ``bssid``.
        """
        data: dict[str, object] = {
            "index": int(m.group("index")),
            "ssid": m.group("ssid").strip(),
        }
        groups = m.groupdict()
        if groups.get("bssid"):
            data["said_bssid"] = groups["bssid"]
        if groups.get("channel"):
            data["channel"] = int(groups["channel"])
        if groups.get("rssi"):
            data["rssi"] = int(groups["rssi"])
        return ParsedEvent(event_type="ap_found", data=data, raw=line)

    def get_commands(self) -> list[CommandInfo]:
        """Return the confirmed BW16 Vampire Deauther command set.

        Transmit operations (deauth, beacon spam) are annotated ``lab-only``:
        they emit 802.11 frames and must only be run in an authorized,
        controlled environment.
        """
        return [
            CommandInfo(
                "AT+SCAN",
                "Scanning",
                "Scan for WiFi networks (2.4 + 5 GHz)",
            ),
            CommandInfo(
                # Placeholder embedded in the name so the device-tab arg-entry prompts for the index
                # and sends "AT+DEAUTHIDX=<value>"; a bare "AT+DEAUTHIDX" would be sent value-less.
                "AT+DEAUTHIDX=<idx>",
                "Offensive",
                "Deauth the network at scan index n",
                "idx",
                danger="lab-only",
            ),
            CommandInfo(
                "AT+DEAUTHIDX=ALL",
                "Offensive",
                "Deauth all scanned networks",
                danger="lab-only",
            ),
            # The shipped firmware (km0_km4_image2.bin, b279c98) handles the all-network action
            # separately from the indexed action.
            CommandInfo(
                "AT+DEAUTHALL",
                "Offensive",
                "Deauth all networks (firmware's dedicated deauth-all command)",
                danger="lab-only",
            ),
            # Deauth by SSID NAME (distinct from the index/ALL forms). Grounded in the shipped
            # km0_km4_image2.bin: literal "AT+DEAUTH=" + handlers "[DEAUTH] Deauthing: " /
            # "[ERROR] SSID not found".
            CommandInfo(
                "AT+DEAUTH=<ssid>",
                "Offensive",
                "Deauth the network with this SSID name",
                "ssid",
                danger="lab-only",
            ),
            CommandInfo(
                "AT+BEACONRANDOM=<count>",
                "Offensive",
                "Beacon spam n random SSIDs",
                "count",
                danger="lab-only",
            ),
            # Beacon-spam ONE specific SSID (distinct from the random form). Grounded in the .bin:
            # literal "AT+BEACON=" + handler "[BEACON] Spamming SSID: ".
            CommandInfo(
                "AT+BEACON=<ssid>",
                "Offensive",
                "Beacon spam this specific SSID",
                "ssid",
                danger="lab-only",
            ),
            CommandInfo(
                "AT+STOP",
                "System",
                "Stop the current operation",
            ),
        ]

    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        """Format a command string for serial transmission (AT+ convention).

        With no args the command name is returned verbatim
        (``format_command("AT+SCAN") -> "AT+SCAN"``). With args, the first
        value is appended after ``=``
        (``format_command("AT+DEAUTHIDX", {"idx": "ALL"}) -> "AT+DEAUTHIDX=ALL"``).
        Empty / falsy arg values are ignored so the bare command name is sent.
        """
        if args:
            for val in args.values():
                text = str(val).strip()
                if text:
                    return f"{cmd}={text}"
        return cmd

    def identify(self, line: str) -> bool:
        """Return True if the line is BW16 / RTL8720DN output.

        The Vampire's own ``[Vampire Deauther Ready]``, or a line that begins with an AT+
        command echo or a Realtek Ameba-D / rltk_wlan boot word of the RTL8720DN ROM and SDK.
        A scan prints names chosen by others inside its rows, so a marker inside a line claims
        nothing.
        """
        line = line.strip()
        return line == "[Vampire Deauther Ready]" or line.startswith(
            ("AT+", "RTL_HalBleMacInit", "rltk_wlan", "hci_read_rom_check", "AmebaD"))


# Vampire reports no BSSID. Keep each index tied to the device that supplied it and omit actions
# without an index. A name containing a line break can forge a final row with a plausible
# number. The board uses its own list and cannot confirm which network occupies that row.
NUMBER_NOTE = ("The board acts on its own row {index}, and the name the app shows for it was "
               "read from the board's list, which a device nearby can write into.")

TARGET_ACTIONS: dict[TargetType, list[TargetAction]] = {
    TargetType.AP: [
        TargetAction(
            "Deauth (this index)",
            "AT+DEAUTHIDX={index}",
            "Deauth the AP at its BW16 scan index — lab-only, illegal to operate over the air; valid only "
            "for the BW16 that scanned it.",
            ActionCategory.ATTACK,
        ),
    ],
}


from src.core.broadcast import BroadcastVerb  # noqa: E402  (bottom import avoids a cycle)

BROADCAST_CAPABILITIES = {
    BroadcastVerb.FIND_APS:    ((), "AT+SCAN"),
    BroadcastVerb.DEAUTH_ALL:  ((), "AT+DEAUTHIDX=ALL"),
    BroadcastVerb.BEACON_SPAM: ((), "AT+BEACONRANDOM=20"),
    BroadcastVerb.STOP_ALL:    ((), "AT+STOP"),
}
