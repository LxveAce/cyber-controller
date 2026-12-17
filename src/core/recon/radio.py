"""Recon listening through a board that runs ESP32 Marauder.

A survey sends the board one command to start a scan and one to stop it, and in between turns
what the board prints into sightings. It opens no port and writes to none itself. The app
hands it what it needs (:class:`Boards`): which boards are there, the app's one gated send, the
parsed lines of a port, and when the port last read bytes. :class:`Link` is one job's use of
those, and the scans of a joined network (:mod:`radio_net`) hold one too.

What the board prints, and when, is from the firmware source at v1.20.0 (511bb36):
``scanall`` and ``sniffbt`` print a start line only when they do start
(``CommandLine.cpp:759, 985-986, 1391``), and ``stopscan`` prints a line when it has stopped
whatever was running (``:374-392``). Nothing here ran on a board.
"""
from __future__ import annotations

import queue
import re
import time
from dataclasses import dataclass
from typing import Callable, Protocol

from src.core.command_secrets import without_secrets

from .model import Scan

#: How long the board is given to print its start line. It prints it in the same call that
#: echoes the command, so a board that has not printed it after this long is not going to.
START_WITHIN_S = 3.0
#: How long the board is given to say that it stopped.
STOP_WITHIN_S = 2.0
POLL_S = 0.1


class RadioRefused(Exception):
    """The board was sent nothing, or the job cannot run. The message is for the user."""


class SendNotKnown(RadioRefused):
    """The send of a command broke off with an error: the board may have taken it. The message
    is for the user."""


SEND_NOT_KNOWN = ("Sending {command} to the board on {port} broke off with an error, so this app "
                  "cannot tell whether the board took it. If the board is scanning, send stopscan "
                  "from the Console.")


@dataclass(frozen=True)
class BoardInfo:
    port: str
    #: What the board said its version is, or "" when it did not say.
    version: str = ""

    @property
    def scanner(self) -> str:
        """The scan's ``scanner`` field. A version the board did not report is left out, not
        made up."""
        return " ".join(filter(None, ("ESP32 Marauder", self.version, "on", self.port)))


class Boards(Protocol):
    """What a radio job needs from the app."""

    def list(self) -> list[BoardInfo]:
        """The connected boards that run Marauder."""
        ...

    def send(self, port: str, command: str) -> None:
        """Send one command through the app's own gated send. Raises :class:`RadioRefused`
        with the reason when the board was sent nothing, and :class:`SendNotKnown` when the
        send broke off with an error and the board may have taken the command."""
        ...

    def watch(self, port: str, heard: Callable[[str, dict, str], None]) -> Callable[[], None]:
        """Call ``heard(event type, data, the line)`` for each parsed line of *port*, on the
        thread that reads the port. Returns what stops it."""
        ...

    def connected(self, port: str) -> bool:
        """Whether the port is still open."""
        ...

    def heard_at(self, port: str) -> object:
        """The reader's stamp of the last read of *port* that held a byte, or None before any
        came. A line end on its own and a piece of a line count, though they make no parsed
        line. Only a change is read from it."""
        ...


@dataclass(frozen=True)
class Mode:
    command: str
    label: str
    #: The parser's event for "the board was seen to start this scan": its type, and one
    #: field of its data with the value it must have.
    started: tuple[str, str, str]


MODES = {
    "wifi": Mode("scanall", "Wi-Fi survey", ("ap_list_restarted", "cause", "scanall")),
    "bluetooth": Mode("sniffbt", "Bluetooth survey", ("scan_started", "scan", "bluetooth")),
}
#: What the parser makes of the board saying that it stopped.
STOPPED = ("scan_stopped", "", "")
NOT_STARTED = ("The board did not start the scan. It starts none while another one is running. "
               "Stop that one (stopscan in the Console) and try again.")
# The stop line is one a name can write, so the words say what the app knows: a stopscan it
# wrote went to the board, and the parser then read a stop line.
STOPPED_ELSEWHERE = ("A stopscan was sent to this board from outside this survey, so the survey "
                     "ended and sent no stop of its own. If the board is still scanning, send "
                     "stopscan from the Console.")
NOT_CONFIRMED = ("The board did not say that it stopped. Send stopscan from the Console if it "
                 "is still scanning.")
# WiFiScan.cpp:1455-1469: the line end of a Bluetooth row is inside #ifdef HAS_SCREEN.
LATE_ROWS = ("The board printed its rows only when the scan was stopped. A build with no screen "
             "prints Bluetooth rows with no line end, so they were all read at the stop and "
             "carry its time.")


_ECHO = re.compile(r"(\s*(?:>\s*)?#)(.*)", re.DOTALL)


def _recorded(line: str) -> str:
    """*line* as a job's output keeps it.

    The board echoes every command it takes, and one typed in the Console while the job runs
    is echoed into this output too. Such a command can carry a password
    (``join -a 0 -p ...``). It is left out here by the rule the activity log uses."""
    echo = _ECHO.fullmatch(line)
    return echo.group(1) + without_secrets(echo.group(2))[0] if echo else line


def _says(event: tuple[str, dict], wanted: tuple[str, str, str]) -> bool:
    kind, key, value = wanted
    return event[0] == kind and (not key or event[1].get(key) == value)


#: Put among the heard lines where a send begins, on the sending thread: a line handed on in
#: front of it is no answer to that command, but one the port's reader had read and not yet
#: handed on when the send began comes behind it and is taken as an answer all the same.
_SEND_BEGAN = object()


class Link:
    """One job's conversation with its board: the parsed lines of its port, one at a time, each
    put into the job's output as it is taken."""

    def __init__(self, boards: Boards, board: BoardInfo, on_output: Callable[[str], None],
                 clock: Callable[[], float], poll_s: float) -> None:
        self.board, self.clock, self.poll_s = board, clock, poll_s
        self._boards, self._on_output = boards, on_output
        self._heard: queue.Queue[tuple[str, dict, str] | object] = queue.Queue()
        self._stamp: object = None
        self._unwatch: Callable[[], None] = lambda: None
        #: Sends whose beginning is still among the unread lines.
        self._sends_unread = 0

    def open(self) -> None:
        """Start hearing the port. Raises :class:`RadioRefused` when nothing reads it."""
        self._unwatch = self._boards.watch(self.board.port,
                                           lambda *parsed: self._heard.put(parsed))

    def close(self) -> None:
        self._unwatch()

    def send(self, command: str) -> None:
        """One command through the app's gated send. Raises :class:`RadioRefused` with the
        reason when the board was sent nothing, and :class:`SendNotKnown` when it cannot tell.

        The watch is open before the send, so an answer the board prints before the write
        returns is heard. A line handed on before the send began is no answer to it, but one
        the reader had read by then and hands on after can still be taken for its answer."""
        self._sends_unread += 1
        self._heard.put(_SEND_BEGAN)
        self._boards.send(self.board.port, command)

    def connected(self) -> bool:
        return self._boards.connected(self.board.port)

    def heard(self) -> bool:
        """Whether the port read bytes since this was last asked, also bytes that made no line.
        The serial reader's stamp has the resolution of the system's clock, so a read within the
        same tick as the last one seen is not told apart from it."""
        stamp = self._boards.heard_at(self.board.port)
        heard, self._stamp = stamp != self._stamp, stamp
        return heard

    def one(self, wait_s: float) -> tuple[str, dict] | None:
        """The next parsed line within *wait_s*, put into the output, or None."""
        while True:
            try:
                heard = self._heard.get(timeout=max(0.0, wait_s))
            except queue.Empty:
                return None
            if heard is not _SEND_BEGAN:
                break
            self._sends_unread -= 1
        event_type, data, line = heard
        self._on_output(_recorded(line))
        return event_type, data if isinstance(data, dict) else {}

    def wait_for(self, wanted: tuple[str, str, str], within_s: float,
                 otherwise: Callable[[tuple[str, dict]], object] | None = None) -> dict | None:
        """Read lines until *wanted* is handed on after the last send began, and give the data
        of that line. None when the time is up. Every other line goes to *otherwise*. The same
        line handed on before that send is shown and is nothing more: it answers no command of
        this job, and it is no row. One the reader read before the send and handed on after it
        is taken like the board's answer."""
        deadline = self.clock() + within_s
        while self.clock() < deadline:
            event = self.one(min(self.poll_s, deadline - self.clock()))
            if event is None:
                continue
            if _says(event, wanted):
                if not self._sends_unread:
                    return event[1]
                continue
            if otherwise is not None:
                otherwise(event)
        return None


def run_survey(boards: Boards, board: BoardInfo, mode: Mode, seconds: float | None, *,
               take: Callable[[str, dict], bool], on_output: Callable[[str], None],
               should_cancel: Callable[[], bool], clock: Callable[[], float] = time.monotonic,
               poll_s: float = POLL_S, on_idle: Callable[[], None] | None = None,
               **_hosts_and_progress) -> Scan:
    """Listen with *board* until it is stopped, *seconds* have passed or the board is gone.

    *take* is given every parsed line from the start line on, decides what a sighting is, and
    says whether the line was one. The result says how the survey ended. It is ``done`` when
    it was stopped or its time was up: a survey has no end of its own, so being stopped is how
    it finishes. The service's hooks for hosts and progress are taken and not used: a survey
    has neither. *poll_s* is how long one wait for a line lasts before the survey looks at the
    time and at its stop flag again. A timed-out wait gives the service a chance to
    save pending sightings even if the board stays silent.
    """
    result = Scan(engine="radio", label=mode.label, command=mode.command, scanner=board.scanner)
    link = Link(boards, board, on_output, clock, poll_s)
    seen = {"listening": 0, "stopping": 0}     # sightings, by when their rows were read

    def taken(event: tuple[str, dict], when: str) -> None:
        if take(*event):
            seen[when] += 1

    try:
        link.open()
    except RadioRefused as refused:
        result.state, result.message = "failed", str(refused)
        return result
    try:
        try:
            link.send(mode.command)
        except RadioRefused as refused:
            result.state, result.message = "failed", str(refused)
            return result
        if link.wait_for(mode.started, START_WITHIN_S) is None:
            # Nothing was started, so nothing is stopped: a scan that runs is somebody else's.
            result.state, result.message = "failed", NOT_STARTED
            return result

        began = clock()
        while not should_cancel() and (seconds is None or clock() - began < seconds):
            if not link.connected():
                result.state = "interrupted"
                result.message = (f"The board on {board.port} was disconnected. What it had "
                                  "seen is kept.")
                return result
            event = link.one(poll_s)
            if event is None:
                if on_idle is not None:
                    on_idle()
                continue
            if _says(event, STOPPED):
                result.state, result.message = "done", STOPPED_ELSEWHERE
                return result
            taken(event, "listening")

        result.state = "done"
        try:
            link.send("stopscan")
        except SendNotKnown as not_known:
            result.warnings.append(str(not_known))
            return result
        except RadioRefused as refused:
            result.warnings.append(f"The board could not be told to stop: {refused}")
            return result
        # Rows the board printed before it stopped are sightings like the ones before them.
        if link.wait_for(STOPPED, STOP_WITHIN_S, lambda event: taken(event, "stopping")) is None:
            result.warnings.append(NOT_CONFIRMED)
        if mode is MODES["bluetooth"] and seen["stopping"] and not seen["listening"]:
            result.warnings.append(LATE_ROWS)
        return result
    finally:
        link.close()
