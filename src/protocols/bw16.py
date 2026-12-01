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

from src.models.action import ActionCategory, TargetAction
from src.models.target import TargetType
from src.protocols.base import BaseProtocol, CommandInfo, ParsedEvent

# --- Regex patterns for BW16 / Vampire Deauther serial output ---

# Vampire Deauther scan line — CONFIRMED on RTL8720DN hardware (115200 baud):
#   "0: KashPatels007 (CH 1, RSSI -42)"
#   "14:  (CH 136, RSSI -77)"   <- empty SSID (hidden net); CH 36-165 == 5 GHz
# The SSID may contain spaces or be empty; channel + RSSI are always present.
_RE_AP_VAMPIRE = re.compile(
    # SSID capture bounded ({0,64}?) so a long line missing "(CH ..." can't drive O(n^2) regex
    # backtracking (the lazy dot and the trailing \s* overlap on whitespace) and pin the serial
    # reader thread on a ~64 KiB un-terminated flush. A real SSID is <=32 octets (may be empty).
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

# Bracketed status tags emitted by the Vampire firmware — CONFIRMED:
#   "[SCAN] Starting...", "[SCAN] Complete.", "[SCAN] Results:",
#   "[ERROR] Unknown command: AT", "[SYS] ..."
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

    # ── Parsing ──────────────────────────────────────────────────────

    def parse_line(self, line: str) -> ParsedEvent | None:
        """Parse a single BW16 serial output line.

        Returns an ``ap_found`` event for a recognised scan-list entry, a
        ``status`` event for ``OK`` / ``ERROR`` acknowledgements, and an
        ``info`` event for any other non-empty line (boot / SDK noise, unknown
        output). Blank lines return ``None``.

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
        line = line.strip()
        if not line:
            return None

        run = self._run
        # Scan-list AP entry (confirmed Vampire format first, then fork fallback).
        for pattern in (_RE_AP_VAMPIRE, _RE_AP_BRACKET):
            m = pattern.match(line)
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
        m = _RE_BRACKET_TAG.match(line)
        if m:
            self._run = None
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
            msg = m.group("msg").strip()
            if tag == "ERROR":
                err: dict[str, object] = {"ok": False, "tag": tag}
                if msg:
                    err["message"] = msg
                return ParsedEvent(event_type="status", data=err, raw=line)
            info: dict[str, object] = {"tag": tag}
            if msg:
                info["message"] = msg
            return ParsedEvent(event_type="info", data=info, raw=line)

        self._still_listing |= self._head_expected
        # A real row never splits: a line inside the list that is no row was cut from one.
        if run is not None and run.doubt("broken"):
            return ParsedEvent(event_type="scan_doubt",
                               data={"run": run.number, "doubt": run.said()}, raw=line)

        # Bare AT acknowledgement: OK / ERROR.
        m = _RE_STATUS.match(line)
        if m:
            data: dict[str, object] = {"ok": m.group(1).upper() == "OK"}
            detail = m.group(2).strip()
            if detail:
                data["message"] = detail
            return ParsedEvent(event_type="status", data=data, raw=line)

        # Everything else (RTL8720 boot banner, Ameba SDK noise, unknowns).
        return ParsedEvent(event_type="info", data={"message": line}, raw=line)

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

    # ── Commands ─────────────────────────────────────────────────────

    def get_commands(self) -> list[CommandInfo]:
        """Return the confirmed BW16 Vampire Deauther command set.

        Transmit operations (deauth, beacon spam) are annotated ``lab-only``:
        they emit 802.11 frames and must only be run in an authorized,
        controlled environment.
        """
        return [
            # ---- Scanning ----
            CommandInfo(
                "AT+SCAN",
                "Scanning",
                "Scan for WiFi networks (2.4 + 5 GHz)",
            ),
            # ---- Attack ----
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
            # Firmware's DEDICATED deauth-all command — a distinct token/handler in the shipped
            # km0_km4_image2.bin (sha b279c98): literal "AT+DEAUTHALL" (no "="), own response
            # "[DEAUTH] Deauthing ALL SSIDs" vs the index path's "Deauthing all targets...". Proven
            # distinct (a startsWith("AT+DEAUTHIDX=") match can't catch a no-"=" token), so surfaced.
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
            # ---- System ----
            CommandInfo(
                "AT+STOP",
                "System",
                "Stop the current operation",
            ),
        ]

    # ── Formatting ───────────────────────────────────────────────────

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

    # ── Auto-detection ───────────────────────────────────────────────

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


# --- Target actions: what this protocol can do to each target type ---
# BW16 selects scan results by INDEX (AT+DEAUTHIDX=<n>), not by MAC, and its Vampire scan prints no BSSID.
# The ingest layer keeps those APs under a synthetic source-tagged key with their scan index, and the
# resolver only offers this {index} action for APs THIS BW16 discovered (source-restricted) and drops it
# when no index is known — a scan index is valid only for its own device's list.
#: Said with every action that sends the board a number. The board acts on its own row of that
#: number and cannot be asked what stands there, and a name that closes its own row on the
#: board's last one prints a row whose number rises, which no rule of the parser can tell from
#: a network's.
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


# --- Unified Action Broadcast capability map (verb -> (pre_commands, command)).
# Commands are each firmware's NATIVE realization; absent verb == device skipped. ---
from src.core.broadcast import BroadcastVerb  # noqa: E402  (bottom import avoids a cycle)

BROADCAST_CAPABILITIES = {
    BroadcastVerb.FIND_APS:    ((), "AT+SCAN"),
    BroadcastVerb.DEAUTH_ALL:  ((), "AT+DEAUTHIDX=ALL"),
    BroadcastVerb.BEACON_SPAM: ((), "AT+BEACONRANDOM=20"),
    BroadcastVerb.STOP_ALL:    ((), "AT+STOP"),
}
